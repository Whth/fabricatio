//! Deployment wrapper with usage tracking and rate limiting.
//!
//! This module provides a [`Deployment`] wrapper that adds quota management,
//! rate limiting, and usage tracking to any model implementation.
//!
//! # Usage
//!
//! Deployments are typically created through a [`Router`] and used to manage
//! LLM requests with built-in RPM/TPM quotas.
//!
//! ```ignore
//! use thryd::{Deployment, OpenaiModel};
//! use secrecy::SecretString;
//! use std::sync::Arc;
//!
//! let provider = Arc::new(OpenaiCompatible::openai(api_key));
//! let model = OpenaiModel::new("gpt-4".to_string(), provider);
//!
//! let deployment = Deployment::new(Box::new(model))
//!     .with_usage_constrain(
//!         Some(60),      // 60 requests per minute
//!         Some(100_000), // 100,000 tokens per minute
//!     );
//! ```
//!
//! [`Router`]: crate::route::Router

use crate::model::{CompletionModel, CompletionRequest, EmbeddingModel, EmbeddingRequest, Model};
#[cfg(feature = "jev")]
use crate::model::{EvaluationModel, EvaluationRequest, EvaluationResponse};
use crate::tracker::{Admission, count_token};
use crate::{
    CompletionResponse, EmbeddingResponse, RankingResponse, RerankerModel, RerankerRequest, Result,
    ThrydError, UsageTracker,
};
use tokio::sync::Mutex;
use tokio::time::{Duration, sleep};
use tracing::{debug, trace};

/// Runs the blocking admission loop shared by all `Deployment` acquire methods.
///
/// `$admit` is evaluated while the tracker lock is held, so the check and the
/// recording it performs stay atomic. The sleep happens after the guard drops,
/// letting other callers reach the tracker while this one waits.
///
/// `$request_tokens` is reported by [`ThrydError::QuotaUnsatisfiable`] and
/// `$note` labels the debug line.
macro_rules! acquire_loop {
    ($self:ident, $request_tokens:expr, $note:literal, $method:ident $args:tt) => {
        let Some(tracker) = &$self.usage_tracker else {
            return Ok(());
        };
        loop {
            let admission = { tracker.lock().await.$method $args };
            match admission {
                Admission::Acquired => return Ok(()),
                Admission::Impossible => {
                    return Err(ThrydError::QuotaUnsatisfiable {
                        request_tokens: $request_tokens,
                    });
                }
                Admission::Wait { millis } => {
                    debug!(
                        "`{}` {}, sleeping {millis}ms",
                        $self.model.identifier(),
                        $note
                    );
                    sleep(Duration::from_millis(millis)).await;
                }
            }
        }
    };
}

/// A deployment wrapper that adds usage tracking and rate limiting to a model.
///
/// `Deployment<M>` wraps any model implementing the [`Model`] trait and provides:
/// - Configurable RPM (requests per minute) and TPM (tokens per minute) quotas
/// - Automatic usage tracking for all requests
/// - Capacity checking and wait-for-capacity operations
/// - Unified interface for completion, embedding, and reranking
///
/// # Type Parameters
///
/// - `M`: The underlying model type that implements `Model` (and optionally
///   `CompletionModel`, `EmbeddingModel`, or `RerankerModel`)
///
/// # Example
///
/// ```ignore
/// use thryd::{Deployment, OpenaiModel, OpenaiCompatible};
/// use secrecy::SecretString;
///
/// let api_key = SecretString::from("sk-...".to_string());
/// let provider = Arc::new(OpenaiCompatible::openai(api_key));
/// let model = OpenaiModel::new("gpt-4".to_string(), provider);
///
/// let deployment = Deployment::new(Box::new(model))
///     .with_usage_constrain(
///         Some(60),      // 60 RPM
///         Some(100_000), // 100k TPM
///     );
///
/// // Check if deployment has capacity
/// if deployment.is_ready().await {
///     let response = deployment.completion(request).await?;
/// }
/// ```
///
/// [`Model`]: crate::model::Model
pub struct Deployment<M: ?Sized + Model> {
    /// The underlying model being wrapped
    model: Box<M>,
    /// Optional usage tracker for rate limiting (RPM/TPM quotas)
    usage_tracker: Option<Mutex<UsageTracker>>,
}

impl<M: ?Sized + Model> Deployment<M> {
    /// Creates a new `Deployment` wrapping the given model.
    ///
    /// The deployment starts without usage tracking. Use [`with_usage_constrain`]
    /// to add rate limiting after creation.
    ///
    /// # Arguments
    ///
    /// * `model` - A boxed model instance to wrap
    ///
    /// # Example
    ///
    /// ```ignore
    /// let deployment = Deployment::new(Box::new(model));
    /// ```
    ///
    /// [`with_usage_constrain`]: Deployment::with_usage_constrain
    pub fn new(model: Box<M>) -> Deployment<M> {
        Self {
            model,
            usage_tracker: None,
        }
    }

    /// Returns the model identifier string.
    ///
    /// This delegates to the wrapped model's [`Model::identifier`] method.
    ///
    /// # Example
    ///
    /// ```ignore
    /// let id = deployment.identifier();
    /// println!("Using model: {id}");
    /// ```
    pub fn identifier(&self) -> String {
        self.model.identifier()
    }

    /// Configures RPM (requests per minute) and/or TPM (tokens per minute) quotas.
    ///
    /// When quotas are set, the deployment will track usage and enforce rate limits.
    /// If no tracker is configured (i.e., this method not called), all operations
    /// pass through without rate limiting.
    ///
    /// # Arguments
    ///
    /// * `rpm` - Requests per minute limit (None to disable RPM limiting)
    /// * `tpm` - Tokens per minute limit (None to disable TPM limiting)
    ///
    /// # Example
    ///
    /// ```ignore
    /// let deployment = Deployment::new(Box::new(model))
    ///     .with_usage_constrain(
    ///         Some(60),      // Max 60 requests per minute
    ///         Some(100_000), // Max 100,000 tokens per minute
    ///     );
    /// ```
    pub fn with_usage_constrain(mut self, rpm: Option<u64>, tpm: Option<u64>) -> Self {
        debug!(
            "`{}` quota configured: rpm={:?}, tpm={:?}",
            self.model.identifier(),
            rpm,
            tpm
        );
        self.usage_tracker = Some(Mutex::new(UsageTracker::with_quota(tpm, rpm)));
        self
    }

    /// Checks if the deployment has capacity for new requests.
    ///
    /// Returns `true` if there is no rate limit configured, or if both RPM and TPM
    /// quotas have remaining capacity. Returns `false` if at least one quota is exceeded.
    ///
    /// # Example
    ///
    /// ```ignore
    /// if deployment.is_ready().await {
    ///     // Safe to make a request
    ///     let response = deployment.completion(request).await?;
    /// }
    /// ```
    pub async fn is_ready(&self) -> bool {
        if let Some(tracker) = &self.usage_tracker {
            tracker.lock().await.has_capacity()
        } else {
            true
        }
    }

    /// Atomically checks the quotas and records the request when it fits.
    ///
    /// Returns [`Admission::Wait`] without recording when capacity is not yet
    /// available, and [`Admission::Impossible`] when waiting cannot help.
    pub async fn try_acquire(&self, input_tokens: u64) -> Admission {
        match &self.usage_tracker {
            Some(tracker) => tracker.lock().await.try_acquire(input_tokens),
            None => Admission::Acquired,
        }
    }

    /// Blocks until this deployment admits one request of `input_tokens`.
    ///
    /// Admission is atomic: the RPM slot and the estimated TPM tokens are
    /// recorded together, so concurrent callers cannot all pass the check and
    /// then overrun the quota. Sleeps outside the tracker lock.
    ///
    /// # Errors
    ///
    /// Returns [`ThrydError::QuotaUnsatisfiable`] when the request can never fit
    /// the configured quota (for example its tokens exceed TPM, or RPM is zero).
    pub async fn acquire(&self, input_tokens: u64) -> Result<()> {
        acquire_loop!(
            self,
            input_tokens,
            "rate-limited",
            try_acquire(input_tokens)
        );
    }

    /// Blocks until this deployment admits one more RPM slot.
    ///
    /// Used for retries, whose input tokens were already reserved by the first
    /// attempt but which are still real requests against the RPM quota.
    pub async fn acquire_rpm(&self) -> Result<()> {
        acquire_loop!(self, 1, "RPM-limited on retry", try_acquire_rpm());
    }

    /// Reconciles the TPM estimate reserved at admission with the provider-reported
    /// total for the response.
    ///
    /// Only a positive difference is added; a provider reporting less than the
    /// estimate does not refund quota.
    pub async fn record_usage(&self, estimated_tokens: u64, actual_tokens: u64) {
        if let Some(tracker) = &self.usage_tracker {
            tracker
                .lock()
                .await
                .reconcile(estimated_tokens, actual_tokens);
        }
    }

    /// Acquires capacity for the given input and returns `&self`.
    ///
    /// If no rate limits are configured, this returns immediately. Otherwise it
    /// counts the input tokens and waits until both RPM and TPM admit a request
    /// of that size. The admission is recorded, so the caller must dispatch.
    ///
    /// # Arguments
    ///
    /// * `input_text` - The text to calculate token count for TPM tracking
    pub async fn wait_capacity_for(&self, input_text: String) -> Result<&Self> {
        self.acquire(count_token(input_text)).await?;
        Ok(self)
    }

    /// Calculates the minimum cooldown time needed before a request can proceed.
    ///
    /// This is a read-only pre-flight check: nothing is recorded.
    ///
    /// # Returns
    ///
    /// Milliseconds to wait; `0` if no rate limits are configured or capacity is
    /// immediately available; `u64::MAX` if the request can never fit.
    pub async fn min_cooldown_time(&self, token_count: u64) -> u64 {
        if let Some(tracker) = &self.usage_tracker {
            let wait = tracker.lock().await.need_wait_for(token_count);
            trace!("`{}` cooldown: {wait}ms", self.model.identifier());
            wait
        } else {
            0
        }
    }

    /// Makes a completion request through the deployment.
    ///
    /// Requires the wrapped model to implement [`CompletionModel`]. If usage
    /// tracking is configured, both input tokens and output tokens are recorded.
    ///
    /// # Arguments
    ///
    /// * `request` - The completion request parameters
    ///
    /// # Example
    ///
    /// ```ignore
    /// let request = CompletionRequest {
    ///     message: "What is Rust?".to_string(),
    ///     top_p: 0.9,
    ///     temperature: 0.7,
    ///     stream: false,
    ///     max_completion_tokens: 100,
    ///     presence_penalty: 0.0,
    ///     frequency_penalty: 0.0,
    /// };
    ///
    /// let response = deployment.completion(request).await?;
    /// ```
    ///
    /// [`CompletionModel`]: crate::model::CompletionModel
    pub async fn completion(&self, request: CompletionRequest) -> Result<CompletionResponse>
    where
        M: CompletionModel,
    {
        debug!("`{}` completion request", self.model.identifier());
        let res = self.model.completion(request).await;
        debug!(
            "`{}` completion {}",
            self.model.identifier(),
            if res.is_ok() { "succeeded" } else { "failed" }
        );
        res
    }
    /// * `request` - The embedding request parameters
    ///
    /// # Example
    ///
    /// ```ignore
    /// let request = EmbeddingRequest {
    ///     texts: vec![
    ///         "Hello, world!".to_string(),
    ///         "How are you?".to_string(),
    ///     ],
    /// };
    ///
    /// let embeddings = deployment.embedding(request).await?;
    /// ```
    ///
    /// [`EmbeddingModel`]: crate::model::EmbeddingModel
    pub async fn embedding(&self, request: EmbeddingRequest) -> Result<EmbeddingResponse>
    where
        M: EmbeddingModel,
    {
        debug!(
            "`{}` embedding request ({} texts)",
            self.model.identifier(),
            request.texts.len()
        );
        let res = self.model.embedding(request).await;
        debug!(
            "`{}` embedding {}",
            self.model.identifier(),
            if res.is_ok() { "succeeded" } else { "failed" }
        );
        res
    }

    /// Makes a reranking request through the deployment.
    ///
    /// Requires the wrapped model to implement [`RerankerModel`]. If usage
    /// tracking is configured, document tokens are recorded.
    ///
    /// # Arguments
    ///
    /// * `request` - The reranking request parameters
    ///
    /// # Example
    ///
    /// ```ignore
    /// let request = RerankerRequest {
    ///     documents: vec!["doc1".to_string(), "doc2".to_string()],
    ///     query: "What is Rust?".to_string(),
    /// };
    ///
    /// let ranking = deployment.rerank(request).await?;
    /// ```
    ///
    /// [`RerankerModel`]: crate::model::RerankerModel
    pub async fn rerank(&self, request: RerankerRequest) -> Result<RankingResponse>
    where
        M: RerankerModel,
    {
        debug!(
            "`{}` rerank request ({} docs)",
            self.model.identifier(),
            request.documents.len()
        );
        let res = self.model.rerank(request).await;
        debug!(
            "`{}` rerank {}",
            self.model.identifier(),
            if res.is_ok() { "succeeded" } else { "failed" }
        );
        res
    }

    /// Makes an evaluation request through the deployment.
    ///
    /// Requires the wrapped model to implement [`EvaluationModel`]. If usage
    /// tracking is configured, the tokens the API reported for the evaluation are recorded.
    ///
    /// # Arguments
    ///
    /// * `request` - The state to evaluate, and the questions to ask about it
    ///
    /// # Example
    ///
    /// ```ignore
    /// let request = EvaluationRequest::new("The payouts have been failing for 3 days.")
    ///     .with_question("is_urgent", Question::noul("Does this convey urgency?"));
    ///
    /// let answers = deployment.evaluate(request).await?;
    /// ```
    ///
    /// [`EvaluationModel`]: crate::model::EvaluationModel
    #[cfg(feature = "jev")]
    pub async fn evaluate(&self, request: EvaluationRequest) -> Result<EvaluationResponse>
    where
        M: EvaluationModel,
    {
        debug!(
            "`{}` evaluation request ({} questions)",
            self.model.identifier(),
            request.questions.len()
        );
        let res = self.model.evaluate(request).await;
        debug!(
            "`{}` evaluation {}",
            self.model.identifier(),
            if res.is_ok() { "succeeded" } else { "failed" }
        );
        res
    }
}
