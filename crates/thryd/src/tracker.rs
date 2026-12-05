use crate::utils::{TimeStamp, current_timestamp};
use crate::{BUCKET_COUNT, MINUTE_MS};
use cached::macros::cached;

/// Counts tokens in a string using tiktoken's o200k_base encoding.
///
/// This function is memoized via the `#[cached]` attribute, meaning repeated calls
/// with the same input string will return the cached result without recomputing.
///
/// # Arguments
/// * `string` - The text string to count tokens for
///
/// # Returns
/// * `u64` - The number of tokens in the string
///
/// # Example
/// ```rust
/// use thryd::tracker::count_token;
///
/// let tokens = count_token("Hello, world!".to_string());
/// println!("Token count: {}", tokens);
/// ```
#[cached]
pub fn count_token(string: String) -> u64 {
    tiktoken_rs::o200k_base_singleton()
        .encode_ordinary(string.as_str())
        .len() as u64
}

/// A quota value representing either requests-per-minute (RPM) or tokens-per-minute (TPM).
///
/// This is a type alias for `u64`, distinguishing quota values from other numeric types
/// in the codebase.
pub type Quota = u64;

/// Outcome of asking the tracker for capacity.
///
/// [`UsageTracker::try_acquire`] returns this; the tracker has already recorded the
/// request when [`Admission::Acquired`] is returned, so the caller can dispatch
/// immediately without racing another caller.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Admission {
    /// Capacity is available and this request has been recorded.
    Acquired,
    /// Not enough capacity right now. Nothing was recorded.
    ///
    /// `millis` is the time until enough of the window has expired; calling again
    /// after that delay is expected to succeed.
    Wait { millis: u64 },
    /// The request can never fit the configured quota (for example its token
    /// count exceeds the TPM quota, or the RPM quota is zero). Waiting cannot help.
    Impossible,
}

impl Admission {
    /// Milliseconds to wait, or `0` for [`Admission::Acquired`] / [`Admission::Impossible`].
    #[inline]
    fn wait_ms(self) -> u64 {
        match self {
            Admission::Wait { millis } => millis,
            Admission::Acquired | Admission::Impossible => 0,
        }
    }
}

/// A single time bucket in the sliding window rate limiting algorithm.
///
/// Each bucket tracks usage for a specific 1-second interval and the timestamp of
/// its first use in the current window. Buckets are valid for `MINUTE_MS`
/// milliseconds from that timestamp.
#[derive(Default, Debug)]
struct UsageBucket {
    /// Cumulative usage recorded in this bucket.
    used: Quota,
    /// Timestamp of the first use in the current window.
    at: TimeStamp,
}

impl UsageBucket {
    /// Resets the bucket to zero usage at the given timestamp.
    #[inline]
    fn reset(&mut self, timestamp: TimeStamp) -> &mut Self {
        self.used = 0;
        self.at = timestamp;
        self
    }

    /// Expires the bucket when its usage has left the sliding window.
    #[inline]
    fn expired(&mut self, timestamp: TimeStamp) -> &mut Self {
        if timestamp.saturating_sub(self.at) >= MINUTE_MS as TimeStamp {
            self.reset(timestamp)
        } else {
            self
        }
    }

    /// Returns `Some(self)` when the bucket is still inside the sliding window.
    #[inline]
    fn valid(&self, timestamp: TimeStamp) -> Option<&Self> {
        (timestamp.saturating_sub(self.at) < MINUTE_MS as TimeStamp).then_some(self)
    }

    /// Increments the bucket usage by one request.
    #[inline]
    fn add_one(&mut self, timestamp: TimeStamp) {
        self.add(1, timestamp)
    }

    /// Adds a quota amount to this bucket, first expiring it if necessary.
    fn add(&mut self, val: u64, timestamp: TimeStamp) {
        self.expired(timestamp);
        if self.used == 0 {
            // A fresh bucket records when its usage started, so it expires exactly
            // one window after the first request rather than one window after epoch.
            self.at = timestamp;
        }
        self.used = self.used.saturating_add(val);
    }
}

/// A collection of time buckets implementing sliding window rate limiting.
///
/// `UsageBuckets` manages `BUCKET_COUNT` buckets, each representing a 1-second
/// slot in a 60-second sliding window. This provides more accurate rate limiting
/// than a fixed window because a burst near the boundary is spread across the
/// buckets it actually occupies.
#[derive(Debug)]
struct UsageBuckets {
    /// Array of time buckets covering the sliding window.
    buckets: [UsageBucket; BUCKET_COUNT],
    /// The maximum quota allowed within the sliding window.
    quota: Quota,
}

impl UsageBuckets {
    /// Creates a new `UsageBuckets` with the specified quota limit.
    fn with_quota(quota: u64) -> Self {
        Self {
            quota,
            ..Self::default()
        }
    }

    /// Returns a mutable reference to the bucket for a given timestamp.
    ///
    /// The bucket index is calculated via `(timestamp / 1000) % BUCKET_COUNT`,
    /// mapping millisecond timestamps to 1-second bucket slots.
    fn get_bucket_mut(&mut self, timestamp: &TimeStamp) -> &mut UsageBucket {
        self.buckets
            .get_mut(((timestamp / 1000) % BUCKET_COUNT as TimeStamp) as usize)
            .unwrap()
    }

    /// Calculates total usage across all valid buckets in the current window.
    fn used(&self, now: TimeStamp) -> Quota {
        self.buckets
            .iter()
            .filter_map(|e| e.valid(now))
            .map(|e| e.used)
            .sum()
    }

    /// Calculates remaining quota available in the current window.
    fn remaining_quota(&self, now: TimeStamp) -> Quota {
        self.quota.saturating_sub(self.used(now))
    }

    /// Returns all valid (non-expired) buckets sorted by start timestamp.
    fn all_valid(&self, now: TimeStamp) -> Vec<&UsageBucket> {
        let mut seq: Vec<&UsageBucket> = self.buckets.iter().filter_map(|e| e.valid(now)).collect();
        seq.sort_by_key(|e| e.at);
        seq
    }

    /// Decides whether `need` more quota fits now, can fit after a wait, or never fits.
    fn wait_for(&self, need: Quota, now: TimeStamp) -> Admission {
        let remaining = self.remaining_quota(now);
        if need <= remaining {
            return Admission::Acquired;
        }
        if need > self.quota {
            return Admission::Impossible;
        }

        // The deficit is covered by the oldest usage leaving the window first.
        let mut needed = need - remaining;
        for bucket in self.all_valid(now) {
            if bucket.used >= needed {
                let expire_at = bucket.at + MINUTE_MS as TimeStamp;
                let millis = expire_at.saturating_sub(now).min(MINUTE_MS as TimeStamp) as u64;
                return Admission::Wait { millis };
            }
            needed -= bucket.used;
        }

        // Unreachable while `need <= quota`; a full window is the safe answer.
        Admission::Wait { millis: MINUTE_MS }
    }
}

impl Default for UsageBuckets {
    fn default() -> Self {
        Self {
            buckets: core::array::from_fn(|_| UsageBucket::default()),
            quota: 0,
        }
    }
}

/// Tracks API usage using a sliding window algorithm for accurate quota management.
///
/// `UsageTracker` monitors both requests-per-minute (RPM) and tokens-per-minute (TPM)
/// usage against configured quotas. It uses a bucket-based sliding window approach
/// where each bucket represents a 1-second slot.
///
/// # Admission
///
/// [`UsageTracker::try_acquire`] checks both quotas and records the request in one
/// atomic call. [`Deployment::acquire`](crate::deployment::Deployment::acquire) uses
/// it to block until the request is admitted, so concurrent callers cannot all pass
/// a check and then overrun the quota.
///
/// # Example
/// ```rust
/// use thryd::tracker::{Admission, UsageTracker};
///
/// let mut tracker = UsageTracker::with_quota(
///     Some(100_000),  // TPM quota
///     Some(60),       // RPM quota
/// );
///
/// match tracker.try_acquire(1_000) {
///     Admission::Acquired => println!("dispatch now"),
///     Admission::Wait { millis } => println!("wait {millis}ms"),
///     Admission::Impossible => println!("request can never fit the quota"),
/// }
/// ```
///
/// # Thread Safety
/// `UsageTracker` is not `Sync`. For multi-threaded usage, wrap it in a mutex.
#[derive(Default, Debug)]
pub struct UsageTracker {
    /// RPM tracking buckets, `None` if RPM quota is unlimited
    rpm_buckets: Option<UsageBuckets>,
    /// TPM tracking buckets, `None` if TPM quota is unlimited
    tpm_buckets: Option<UsageBuckets>,
}

impl UsageTracker {
    /// Creates a new `UsageTracker` with the specified quotas.
    ///
    /// Pass `None` for a quota type to disable tracking for that dimension.
    ///
    /// # Arguments
    /// * `tpm_quota` - Tokens-per-minute quota limit, or `None` to disable TPM tracking
    /// * `rpm_quota` - Requests-per-minute quota limit, or `None` to disable RPM tracking
    pub fn with_quota(tpm_quota: Option<Quota>, rpm_quota: Option<Quota>) -> Self {
        Self {
            tpm_buckets: tpm_quota.map(UsageBuckets::with_quota),
            rpm_buckets: rpm_quota.map(UsageBuckets::with_quota),
        }
    }

    /// Checks both quotas and records the request when it fits.
    ///
    /// One RPM and `input_tokens` TPM are recorded in the same call that sees the
    /// capacity, so this is safe to call from concurrent tasks wrapping the tracker
    /// in a mutex.
    pub fn try_acquire(&mut self, input_tokens: Quota) -> Admission {
        self.try_acquire_at(input_tokens, current_timestamp())
    }

    /// Read-only version of [`try_acquire`](Self::try_acquire): nothing is recorded.
    pub fn needs(&self, input_tokens: Quota) -> Admission {
        self.evaluate_at(input_tokens, current_timestamp())
    }

    /// Checks and records one RPM slot without consuming TPM.
    ///
    /// Used for retries: a retried HTTP attempt is a real request against the
    /// provider's RPM quota, while its input tokens were already reserved.
    pub fn try_acquire_rpm(&mut self) -> Admission {
        self.try_acquire_rpm_at(current_timestamp())
    }

    /// Reconciles a previously reserved TPM estimate with the provider-reported
    /// total for the response.
    ///
    /// Only a positive difference is added. A provider that reports less than the
    /// estimate leaves the reservation in place, which is the conservative choice
    /// for quota enforcement.
    pub fn reconcile(&mut self, estimated: Quota, actual: Quota) {
        let extra = actual.saturating_sub(estimated);
        if extra == 0 {
            return;
        }
        let now = current_timestamp();
        if let Some(tpm_b) = self.tpm_buckets.as_mut() {
            tpm_b.get_bucket_mut(&now).add(extra, now);
        }
    }

    /// Records a request with a pre-counted token amount.
    ///
    /// This increments the RPM counter by 1 and adds `used_token` to the TPM counter.
    /// Prefer [`try_acquire`](Self::try_acquire) for request dispatch; this method is
    /// for callers that do their own accounting.
    pub fn add_request(&mut self, used_token: Quota) -> &mut Self {
        let now = current_timestamp();
        self.record_at(used_token, now)
    }

    /// Records a request by automatically counting tokens in the input and output text.
    pub fn add_request_raw(&mut self, input_text: String, output_text: String) -> &mut Self {
        self.add_request(count_token(input_text) + count_token(output_text))
    }

    /// Returns the total number of requests in the current sliding window.
    pub fn rpm_usage(&self) -> Option<Quota> {
        self.rpm_buckets
            .as_ref()
            .map(|q| q.used(current_timestamp()))
    }

    /// Returns the remaining request quota available in the current window.
    pub fn remaining_rpm_quota(&self) -> Option<Quota> {
        self.rpm_buckets
            .as_ref()
            .map(|q| q.remaining_quota(current_timestamp()))
    }

    /// Returns the total number of tokens used in the current sliding window.
    pub fn tpm_usage(&self) -> Option<Quota> {
        self.tpm_buckets
            .as_ref()
            .map(|q| q.used(current_timestamp()))
    }

    /// Returns the remaining token quota available in the current window.
    pub fn remaining_tpm_quota(&self) -> Option<Quota> {
        self.tpm_buckets
            .as_ref()
            .map(|q| q.remaining_quota(current_timestamp()))
    }

    /// Calculates the minimum wait time needed before a request with the given
    /// token count can be made without violating rate limits.
    ///
    /// Returns `0` when capacity is available and `u64::MAX` when the request can
    /// never fit the configured quota.
    pub fn need_wait_for(&self, input_token: Quota) -> u64 {
        match self.evaluate_at(input_token, current_timestamp()) {
            Admission::Acquired => 0,
            Admission::Wait { millis } => millis,
            Admission::Impossible => u64::MAX,
        }
    }

    /// Calculates wait time for a request with text that will be token-counted first.
    pub fn need_wait_for_string(&self, input_string: String) -> u64 {
        self.need_wait_for(count_token(input_string))
    }

    /// Checks whether there is capacity to make a request without rate limiting.
    ///
    /// This is a read-only check of one request; nothing is recorded.
    pub fn has_capacity(&self) -> bool {
        matches!(self.needs(1), Admission::Acquired)
    }

    /// Time-parameterised admission decision shared by the public entry points.
    ///
    /// `None` for a dimension means it takes no part in this call: either its
    /// quota is unlimited, or (for an RPM-only retry) it must not be consumed.
    fn evaluate_dimensions(
        &self,
        rpm_need: Option<Quota>,
        tpm_need: Option<Quota>,
        now: TimeStamp,
    ) -> Admission {
        let rpm = match (rpm_need, self.rpm_buckets.as_ref()) {
            (Some(need), Some(buckets)) => buckets.wait_for(need, now),
            _ => Admission::Acquired,
        };
        if matches!(rpm, Admission::Impossible) {
            return Admission::Impossible;
        }

        let tpm = match (tpm_need, self.tpm_buckets.as_ref()) {
            (Some(need), Some(buckets)) => buckets.wait_for(need, now),
            _ => Admission::Acquired,
        };
        if matches!(tpm, Admission::Impossible) {
            return Admission::Impossible;
        }

        let wait = rpm.wait_ms().max(tpm.wait_ms());
        if wait == 0 {
            Admission::Acquired
        } else {
            Admission::Wait { millis: wait }
        }
    }

    /// Read-only admission check for a normal request (one RPM, `input_tokens` TPM).
    fn evaluate_at(&self, input_tokens: Quota, now: TimeStamp) -> Admission {
        // RPM needs one request, TPM needs the input token count. Keeping the two
        // demands separate is what prevents a long prompt from being mistaken for
        // a burst of requests.
        self.evaluate_dimensions(Some(1), Some(input_tokens), now)
    }

    /// Records the requested dimensions when both admit the call at `now`.
    fn admit_at(
        &mut self,
        rpm_need: Option<Quota>,
        tpm_need: Option<Quota>,
        now: TimeStamp,
    ) -> Admission {
        match self.evaluate_dimensions(rpm_need, tpm_need, now) {
            Admission::Acquired => {
                if let (Some(_), Some(buckets)) = (rpm_need, self.rpm_buckets.as_mut()) {
                    buckets.get_bucket_mut(&now).add_one(now);
                }
                if let (Some(need), Some(buckets)) = (tpm_need, self.tpm_buckets.as_mut()) {
                    buckets.get_bucket_mut(&now).add(need, now);
                }
                Admission::Acquired
            }
            other => other,
        }
    }

    /// Records the request when both quotas admit it at `now`.
    fn try_acquire_at(&mut self, input_tokens: Quota, now: TimeStamp) -> Admission {
        self.admit_at(Some(1), Some(input_tokens), now)
    }

    fn try_acquire_rpm_at(&mut self, now: TimeStamp) -> Admission {
        self.admit_at(Some(1), None, now)
    }

    /// Records usage at a supplied timestamp; `add_request` and tests use it.
    fn record_at(&mut self, used_token: Quota, now: TimeStamp) -> &mut Self {
        if let Some(rpm_b) = self.rpm_buckets.as_mut() {
            rpm_b.get_bucket_mut(&now).add_one(now);
        }
        if let Some(tpm_b) = self.tpm_buckets.as_mut() {
            tpm_b.get_bucket_mut(&now).add(used_token, now);
        }
        self
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const WINDOW: TimeStamp = MINUTE_MS as TimeStamp;

    fn bucket_usage(quota: Quota, adds: &[(TimeStamp, Quota)]) -> UsageBuckets {
        let mut b = UsageBuckets::with_quota(quota);
        for &(at, amount) in adds {
            b.get_bucket_mut(&at).add(amount, at);
        }
        b
    }

    #[test]
    fn buckets_accumulate_within_the_same_second() {
        let b = bucket_usage(10, &[(1_000, 1), (1_500, 1), (1_999, 1)]);
        assert_eq!(b.used(1_999), 3);
    }

    #[test]
    fn window_expires_exactly_after_one_minute() {
        let b = bucket_usage(10, &[(0, 1)]);
        assert_eq!(b.used(WINDOW - 1), 1);
        assert_eq!(b.used(WINDOW), 0);
    }

    #[test]
    fn rpm_demand_is_one_request_not_the_token_count() {
        let mut t = UsageTracker::with_quota(Some(100), Some(2));
        // 80 tokens fit TPM; RPM must see one request, not 80.
        assert_eq!(t.try_acquire_at(80, 0), Admission::Acquired);
        // The long prompt must not turn into an impossible RPM demand.
        assert_eq!(
            t.try_acquire_at(80, 1),
            Admission::Wait {
                millis: (WINDOW - 1) as u64
            }
        );
    }

    #[test]
    fn rpm_waits_for_the_oldest_request_to_age_out() {
        let mut t = UsageTracker::with_quota(None, Some(2));
        assert_eq!(t.try_acquire_at(1, 0), Admission::Acquired);
        assert_eq!(t.try_acquire_at(1, 1_000), Admission::Acquired);
        assert_eq!(
            t.try_acquire_at(1, 2_000),
            Admission::Wait {
                millis: (WINDOW - 2_000) as u64
            }
        );
    }

    #[test]
    fn tpm_waits_until_enough_usage_expires() {
        let b = bucket_usage(100, &[(0, 60)]);
        assert_eq!(b.wait_for(40, 1_000), Admission::Acquired);
        assert_eq!(
            b.wait_for(50, 1_000),
            Admission::Wait {
                millis: (WINDOW - 1_000) as u64
            }
        );
    }

    #[test]
    fn over_quota_request_is_impossible() {
        let b = bucket_usage(100, &[]);
        assert_eq!(b.wait_for(101, 0), Admission::Impossible);

        let mut t = UsageTracker::with_quota(None, Some(0));
        assert_eq!(t.try_acquire_at(1, 0), Admission::Impossible);
    }

    #[test]
    fn exhausted_quota_saturates_instead_of_underflowing() {
        let b = bucket_usage(1, &[(0, 5)]);
        assert_eq!(b.remaining_quota(0), 0);
        assert_eq!(b.used(0), 5);
    }

    #[test]
    fn reconcile_only_adds_the_positive_delta() {
        let mut t = UsageTracker::with_quota(Some(1_000), None);
        assert_eq!(t.try_acquire_at(100, 0), Admission::Acquired);
        assert_eq!(t.remaining_tpm_quota_at(0), 900);
        t.reconcile_at(100, 150, 0);
        assert_eq!(t.remaining_tpm_quota_at(0), 850);
        // A provider reporting less than the estimate must not refund quota.
        t.reconcile_at(100, 50, 0);
        assert_eq!(t.remaining_tpm_quota_at(0), 850);
    }

    impl UsageTracker {
        fn remaining_tpm_quota_at(&self, now: TimeStamp) -> Quota {
            self.tpm_buckets
                .as_ref()
                .map(|b| b.remaining_quota(now))
                .unwrap_or(Quota::MAX)
        }

        fn reconcile_at(&mut self, estimated: Quota, actual: Quota, now: TimeStamp) {
            let extra = actual.saturating_sub(estimated);
            if extra > 0
                && let Some(tpm_b) = self.tpm_buckets.as_mut()
            {
                tpm_b.get_bucket_mut(&now).add(extra, now);
            }
        }
    }
}
