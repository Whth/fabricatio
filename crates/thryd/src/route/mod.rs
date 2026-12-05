//! # Request Routing System
//!
//! This module provides the [`Router`] for managing LLM providers, deployments,
//! and routing requests with built-in caching and load balancing.
//!
//! ## Architecture
//!
//! - **Providers**: API backends (OpenAI-compatible, etc.) registered with the router
//! - **Deployments**: Models wrapped with rate limiting and quota tracking
//! - **Groups**: Named collections of deployments for load-balanced routing
//!
//! ## Routing Strategy
//!
//! The router uses a **least-loaded-first** strategy with **first-available** fallback:
//!
//! 1. Iterate all deployments in the target group
//! 2. Find the deployment with minimum cooldown time (load)
//! 3. If a deployment has zero wait time (available), use it immediately
//! 4. Otherwise, select the deployment with lowest projected wait time
//!
//! ## Caching
//!
//! The router supports optional persistent caching via `blake3` hash keys.
//! Cache hits return immediately without calling the model.
//!
//! # Example: Completion Router
//!
//! ```ignore
//! use thryd::{Router, CompletionTag, CompletionRequest};
//! use thryd::provider::OpenaiCompatible;
//! use secrecy::SecretString;
//! use std::sync::Arc;
//!
//! #[tokio::main]
//! async fn main() -> Result<(), Box<dyn std::error::Error>> {
//!     let mut router = Router::<CompletionTag>::default();
//!     router.add_provider(Arc::new(OpenaiCompatible::openai(
//!         SecretString::from("sk-...")
//!     )))?;
//!     router.deploy("default", "openai/gpt-4".into(), Some(60), Some(100_000))?;
//!
//!     let response = router.invoke("default".into(), CompletionRequest {
//!         message: "Hello!".into(),
//!         stream: false,
//!         top_p: None, temperature: None,
//!         max_completion_tokens: Some(100),
//!         presence_penalty: None, frequency_penalty: None,
//!     }, CachePolicy::default()).await?;
//!     println!("{}", response);
//!     Ok(())
//! }
//! ```
//!
//! # Example: Embedding Router
//!
//! ```ignore
//! use thryd::{Router, EmbeddingTag, EmbeddingRequest};
//!
//! let mut router = Router::<EmbeddingTag>::with_cache("./cache.db")?;
//! // ... add providers and deployments ...
//!
//! let embeddings = router.invoke("embed".into(), EmbeddingRequest {
//!     texts: vec!["hello world".into(), "goodbye world".into()]
//! }, CachePolicy::default()).await?;
//! ```

mod retry;
mod tag;

// Re-export public types from submodules
pub use retry::RetryConfig;
#[cfg(feature = "jev")]
pub use tag::EvaluationTag;
pub use tag::{CacheKey, CompletionTag, EmbeddingTag, ModelTypeTag, RerankerTag};

use crate::deployment::Deployment;
use crate::provider::Provider;
use crate::tracker::{Admission, Quota};
use crate::utils::analyze_identifier;
use crate::{PersistentCache, Result, ThrydError};
use dashmap::DashMap;
use dashmap::mapref::one::Ref;
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use tokio::time::{Duration, sleep};
use tracing::*;

use retry::retry_on_transient;

/// Unique identifier for a deployment, format: `"{provider_name}{SEPARATE}{model_name}"`.
pub type DeploymentIdentifier = String;

/// Name for a group of deployments. Requests routed by group name.
pub type RouteGroupName = String;

/// Unique name identifying a provider.
pub type ProviderName = String;

/// Name of a model within its provider.
pub type ModelName = String;

/// Shared reference to a deployment with a specific model type.
pub type DeploymentEntry<Model> = Arc<Deployment<Model>>;

/// Persistent-cache policy for one [`Router::invoke`] call.
///
/// The two flags are independent: a request can serve cache hits without
/// persisting its own result, or bypass the cache entirely.
///
/// | `no_cache` | `no_store` | read | write |
/// |---|---|---|---|
/// | `false` | `false` | yes | yes |
/// | `true`  | `false` | no  | yes — refresh a stale entry |
/// | `false` | `true`  | yes | no — never persist the response |
/// | `true`  | `true`  | no  | no — full bypass |
///
/// `no_cache` alone is what a validation retry wants: re-ask the deployment and
/// overwrite the entry that just failed validation. `no_store` is what a mock or
/// any other volatile response wants: canned output must never become a cache
/// hit for later live requests. The cache key is content-only
/// ([`ModelTypeTag::cache_key`] does not include the deployment), so a dummy
/// response stored under it would be served to a live call with the same prompt
/// bytes.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct CachePolicy {
    /// Skip the cache read; the request always executes on a deployment.
    pub no_cache: bool,
    /// Skip the cache write; the response is returned but never persisted.
    pub no_store: bool,
}

impl CachePolicy {
    /// Read and write — the default policy.
    pub const CACHED: Self = Self {
        no_cache: false,
        no_store: false,
    };

    /// Bypass the read, keep the write-back: refresh a stale entry.
    pub const REFRESH: Self = Self {
        no_cache: true,
        no_store: false,
    };

    /// Serve cache hits, never persist the response.
    pub const NO_STORE: Self = Self {
        no_cache: false,
        no_store: true,
    };

    /// Skip both reads and writes.
    pub const BYPASS: Self = Self {
        no_cache: true,
        no_store: true,
    };

    /// Build a policy from its two flags.
    pub const fn new(no_cache: bool, no_store: bool) -> Self {
        Self { no_cache, no_store }
    }
}

/// Request router with caching and multi-provider support.
///
/// Manages providers, deployments organized in groups, and routes requests
/// using the least-loaded-first strategy. Supports optional persistent caching
/// keyed by request content hash.
///
/// # Type Parameters
///
/// * `Tag` - A [`ModelTypeTag`] implementing the request/response types and model creation
///
/// # Providers
///
/// Providers must be added via [`add_or_update_provider`](Self::add_or_update_provider)
/// before deploying models that require them.
///
/// # Deployments
///
/// Deployments are created implicitly via [`deploy`](Self::deploy), wrapping a
/// model from a provider with optional rate limits (RPM/TPM quotas).
///
/// # Groups
///
/// Groups organize deployments for routing. The same group name can be used
/// across multiple deployments for load balancing.
///
/// # Caching
///
/// Cache is optional and initialized via [`with_cache`](Self::with_cache).
/// When enabled, identical requests (same input text hash) return cached results.
///
/// # Thread Safety
///
/// All operations are safe across threads via internal `DashMap` usage.
pub struct Router<Tag: ModelTypeTag> {
    /// Optional persistent cache for request deduplication.
    /// `None` when caching is disabled.
    cache: Option<PersistentCache>,

    /// Registered providers by name. Thread-safe concurrent map.
    providers: DashMap<ProviderName, Arc<dyn Provider>>,

    /// Deployment groups by name. Each group contains deployments for routing.
    groups: DashMap<RouteGroupName, Vec<DeploymentEntry<Tag::Model>>>,

    /// Retry configuration for transient failures. `None` disables retries.
    retry: std::sync::RwLock<Option<RetryConfig>>,
}

impl<Tag: ModelTypeTag> Router<Tag> {
    /// Create a router with persistent caching enabled.
    ///
    /// # Arguments
    /// * `database_file` - Path to the LMDB cache database directory.
    ///   Created automatically if it doesn't exist.
    ///
    /// # Returns
    /// A new `Router` instance with caching initialized.
    ///
    /// # Example
    ///
    /// ```ignore
    /// let router = Router::<CompletionTag>::with_cache("./llm-cache")?;
    /// ```
    pub fn with_cache(database_file: impl AsRef<Path>) -> Result<Self> {
        Ok(Self {
            cache: Some(PersistentCache::create_or_open(database_file)?),
            ..Self::default()
        })
    }

    /// Enable automatic retry on transient failures with the given configuration.
    ///
    /// # Arguments
    /// * `config` - Retry policy (max retries, backoff parameters).
    pub fn with_retry(self, config: RetryConfig) -> Self {
        *self.retry.write().unwrap() = Some(config);
        self
    }

    /// Update the retry configuration at runtime.
    ///
    /// Pass `None` to disable retries.
    pub fn set_retry(&self, config: Option<RetryConfig>) {
        *self.retry.write().unwrap() = config;
    }

    /// Register or update a provider in the router.
    ///
    /// If a provider with the same name exists, it is replaced.
    ///
    /// # Arguments
    /// * `provider` - The provider instance to register
    ///
    /// # Returns
    /// Self for method chaining.
    ///
    /// # Example
    ///
    /// ```ignore
    /// router.add_or_update_provider(openai_provider.clone());
    /// router.add_or_update_provider(azure_provider.clone());
    /// ```
    pub fn add_or_update_provider(&self, provider: Arc<dyn Provider>) -> &Self {
        debug!(
            "Insert provider `{}`, base_url: `{}`",
            provider.provider_name(),
            provider.endpoint()
        );
        self.providers
            .insert(provider.provider_name().to_string(), provider);
        self
    }

    /// Remove a provider from the router.
    ///
    /// # Arguments
    /// * `provider_name` - Name of the provider to remove
    ///
    /// # Returns
    /// * `Ok(self)` on successful removal
    /// * `Err(ThrydError::Router)` if the provider was not registered
    pub fn remove_provider(&self, provider_name: &str) -> Result<&Self> {
        debug!("Removing provider `{}`", provider_name);
        self.providers.remove(provider_name).ok_or_else(|| {
            ThrydError::Router(format!("Provider with `{}` is not added.", provider_name))
        })?;
        Ok(self)
    }

    /// Add a deployment to a group.
    ///
    /// # Arguments
    /// * `group` - Name of the group to add the deployment to
    /// * `deployment` - The deployment to add
    pub fn add_deployment(
        &self,
        group: RouteGroupName,
        deployment: Deployment<Tag::Model>,
    ) -> Result<&Self> {
        debug!(
            "Adding deployment `{}` to group `{}`",
            deployment.identifier(),
            group
        );
        self.groups
            .entry(group)
            .or_default()
            .push(Arc::new(deployment));
        Ok(self)
    }

    /// Remove a specific deployment from a group.
    ///
    /// # Arguments
    /// * `group` - Name of the group to remove from
    /// * `deployment_identifier` - Identifier of the deployment to remove
    pub fn remove_deployment(
        &self,
        group: &str,
        deployment_identifier: DeploymentIdentifier,
    ) -> Result<&Self> {
        debug!(
            "Removing deployment `{}` from group `{}`",
            deployment_identifier, group
        );
        self.groups
            .get_mut(group)
            .ok_or_else(|| {
                ThrydError::Router(format!("Group with name `{}` is not added.", group))
            })?
            .retain(|deployment| deployment.identifier() != deployment_identifier);
        Ok(self)
    }

    /// Deploy a model to a group with optional rate limits.
    ///
    /// Creates a deployment by looking up the provider in the identifier string
    /// (format: `"{provider_name}{SEPARATE}{model_name}"`) and wrapping the model
    /// with the specified RPM/TPM quotas.
    ///
    /// # Arguments
    /// * `group` - Name of the group to deploy to. Created if doesn't exist.
    /// * `deployment_identifier` - Model identifier in `provider{model}` format.
    /// * `rpm` - Optional requests-per-minute quota limit.
    /// * `tpm` - Optional tokens-per-minute quota limit.
    ///
    /// # Returns
    /// * `Ok(self)` on success
    /// * `Err(ThrydError::Router)` if the provider was not found
    ///
    /// # Example
    ///
    /// ```ignore
    /// // Deploy GPT-4 from OpenAI to the "chat" group
    /// router.deploy(
    ///     "chat".into(),
    ///     "openai/gpt-4".into(),
    ///     Some(60),   // 60 RPM
    ///     Some(100_000), // 100k TPM
    /// )?;
    ///
    /// // Deploy Claude to the same group for load balancing
    /// router.deploy(
    ///     "chat".into(),
    ///     "anthropic/claude-3".into(),
    ///     Some(20),   // 20 RPM
    ///     Some(50_000), // 50k TPM
    /// )?;
    /// ```
    pub fn deploy(
        &self,
        group: RouteGroupName,
        deployment_identifier: DeploymentIdentifier,
        rpm: Option<Quota>,
        tpm: Option<Quota>,
    ) -> Result<&Self> {
        debug!("Deploying `{}` to group `{}`", deployment_identifier, group);
        let d = self.create_deployment(deployment_identifier, rpm, tpm)?;

        self.add_deployment(group, d)
    }

    /// Remove a model deployment from a group.
    ///
    /// # Arguments
    /// * `group` - Name of the group to remove from
    /// * `deployment_identifier` - Identifier of the deployment to remove
    ///
    /// # Returns
    /// * `Ok(self)` on success
    /// * `Err(ThrydError::Router)` if the group or deployment was not found
    pub fn undeploy(
        &self,
        group: RouteGroupName,
        deployment_identifier: DeploymentIdentifier,
    ) -> Result<&Self> {
        debug!(
            "Undeploying `{}` to group `{}`",
            deployment_identifier, group
        );

        self.remove_deployment(group.as_str(), deployment_identifier)
    }

    /// Remove an entire group and all its deployments.
    ///
    /// # Arguments
    /// * `group` - Name of the group to remove
    ///
    /// # Returns
    /// * `Ok(self)` on success
    /// * `Err(ThrydError::Router)` if the group was not found
    pub fn remove_group(&self, group: &str) -> Result<&Self> {
        debug!("Removing group `{}`", group);
        self.groups.remove(group).ok_or_else(|| {
            ThrydError::Router(format!("Group with name `{}` is not added.", group))
        })?;

        Ok(self)
    }

    /// Get a reference to a group's deployment list.
    pub fn get_group(
        &self,
        group: RouteGroupName,
    ) -> Result<Ref<'_, RouteGroupName, Vec<DeploymentEntry<Tag::Model>>>> {
        self.groups
            .get(group.as_str())
            .ok_or_else(|| ThrydError::Router(format!("Group with name `{}` is not added.", group)))
    }

    /// Wait for and atomically admit a request on any deployment in the group.
    ///
    /// Walks the group every round, offering the request to each deployment's
    /// tracker. The first deployment with capacity records the request and wins;
    /// if none has capacity, sleeps for the shortest projected wait and retries.
    /// A request is counted exactly once because admission records it inside the
    /// same lock that grants it.
    ///
    /// # Arguments
    /// * `group` - Name of the group to route to
    /// * `input_tokens` - Estimated prompt tokens for TPM accounting
    ///
    /// # Returns
    /// * `Ok(DeploymentEntry)` - The deployment that admitted the request
    /// * `Err(ThrydError::Router)` - If the group has no deployments
    /// * `Err(ThrydError::QuotaUnsatisfiable)` - If no deployment can ever fit it
    async fn acquire_for(
        &self,
        group: RouteGroupName,
        input_tokens: u64,
    ) -> Result<DeploymentEntry<Tag::Model>> {
        loop {
            // Clone out of the DashMap shard: its guard must not live across the
            // tracker locks or the sleep below.
            let deployments = {
                let g = self.get_group(group.clone())?;
                g.value().to_vec()
            };
            if deployments.is_empty() {
                return Err(ThrydError::Router(format!(
                    "No deployment available for group `{group}`"
                )));
            }

            let mut min_wait = u64::MAX;
            for d in &deployments {
                match d.try_acquire(input_tokens).await {
                    Admission::Acquired => {
                        debug!("  Selected `{}` (admitted)", d.identifier());
                        return Ok(d.clone());
                    }
                    Admission::Wait { millis } => {
                        trace!("  `{}` cooldown: {millis}ms", d.identifier());
                        min_wait = min_wait.min(millis);
                    }
                    Admission::Impossible => {}
                }
            }

            if min_wait == u64::MAX {
                return Err(ThrydError::QuotaUnsatisfiable {
                    request_tokens: input_tokens,
                });
            }

            debug!("All deployments in `{group}` rate-limited; sleeping {min_wait}ms");
            sleep(Duration::from_millis(min_wait)).await;
        }
    }

    /// Create a deployment for a model from a provider.
    ///
    /// # Arguments
    /// * `identifier` - Deployment identifier string
    /// * `rpm` - Optional RPM quota
    /// * `tpm` - Optional TPM quota
    fn create_deployment(
        &self,
        identifier: DeploymentIdentifier,
        rpm: Option<Quota>,
        tpm: Option<Quota>,
    ) -> Result<Deployment<Tag::Model>> {
        let (provider_name, model_name) = analyze_identifier(identifier)?;
        debug!("Creating deployment for `{model_name}` of `{provider_name}`");
        Ok(Deployment::new(Tag::create_model(
            self.get_provider(provider_name)?,
            model_name,
        )?)
        .with_usage_constrain(rpm, tpm))
    }

    /// Get a provider by name.
    pub fn get_provider(&self, provider_name: ProviderName) -> Result<Arc<dyn Provider>> {
        self.providers
            .get(provider_name.as_str())
            .ok_or_else(|| {
                ThrydError::Router(format!("Provider with `{}` is not added.", provider_name))
            })
            .map(|p| p.value().clone())
    }

    /// Invoke a request bypassing the cache read.
    ///
    /// Always calls the LLM directly and writes the result back to cache,
    /// overriding any stale entry so future cached calls get the fresh response.
    /// Shorthand for [`Router::invoke`] with [`CachePolicy::REFRESH`].
    pub async fn invoke_fresh(
        &self,
        send_to: RouteGroupName,
        request: Tag::Request,
    ) -> Result<Tag::Response> {
        self.invoke_fresh_with(send_to, request, CachePolicy::REFRESH)
            .await
    }

    /// [`Self::invoke_fresh`] with an explicit policy: the write-back is skipped
    /// when `policy.no_store` is set.
    async fn invoke_fresh_with(
        &self,
        send_to: RouteGroupName,
        request: Tag::Request,
        policy: CachePolicy,
    ) -> Result<Tag::Response> {
        debug!("Invoke (no-cache read) → group `{send_to}`");
        let estimated = Tag::cont_tokens(&request);
        let d = self.acquire_for(send_to, estimated).await?;
        debug!("Executing request on `{}`", d.identifier());
        let key = Tag::cache_key(&request);
        let rc = self.retry.read().unwrap().clone();
        let res = if let Some(rc) = rc {
            let d2 = d.clone();
            let r2 = request.clone();
            let attempts = Arc::new(AtomicUsize::new(0));
            retry_on_transient(&rc, || {
                let d = d2.clone();
                let r = r2.clone();
                let attempts = Arc::clone(&attempts);
                async move {
                    // The first attempt's RPM slot was taken by `acquire_for`;
                    // each retry is another real request and must take its own.
                    if attempts.fetch_add(1, Ordering::Relaxed) > 0 {
                        d.acquire_rpm().await?;
                    }
                    Tag::execute_request(d, r).await
                }
            })
            .await?
        } else {
            Tag::execute_request(d.clone(), request).await?
        };
        d.record_usage(estimated, Tag::total_response_tokens(&res))
            .await;
        if let Some(cache) = &self.cache {
            if policy.no_store {
                debug!("no_store is set; not caching: {key}");
            } else {
                debug!("Overriding cache for: {key}");
                match &key {
                    CacheKey::Single(k) => {
                        cache.set_ser(k.as_str(), &res)?;
                    }
                    CacheKey::Batch(ks) => {
                        let vals = Tag::breakdown_batch_response(res.clone());
                        for (k, val) in ks.iter().zip(vals) {
                            cache.set_ser(k.as_str(), &val)?;
                        }
                    }
                }
            }
        }
        Ok(res)
    }
}

impl<Tag: ModelTypeTag + Send> Router<Tag> {
    /// Invoke a request, honouring `policy` for both the cache read and the cache write.
    ///
    /// See [`CachePolicy`] for the four combinations of the two flags.
    pub async fn invoke(
        &self,
        send_to: RouteGroupName,
        request: Tag::Request,
        policy: CachePolicy,
    ) -> Result<Tag::Response> {
        debug!(
            "Invoke dispatch: group=`{send_to}`, no_cache={}, no_store={}",
            policy.no_cache, policy.no_store
        );
        if policy.no_cache {
            self.invoke_fresh_with(send_to, request, policy).await
        } else {
            self.invoke_cached_with(send_to, request, policy).await
        }
    }

    /// Read through the cache and write the result back on a miss.
    ///
    /// Shorthand for [`Self::invoke`] with [`CachePolicy::CACHED`].
    pub async fn invoke_cached(
        &self,
        send_to: RouteGroupName,
        request: Tag::Request,
    ) -> Result<Tag::Response> {
        self.invoke_cached_with(send_to, request, CachePolicy::CACHED)
            .await
    }

    /// [`Self::invoke_cached`] with an explicit policy: the write-back of missed
    /// values is skipped when `policy.no_store` is set. Cache hits are still served.
    async fn invoke_cached_with(
        &self,
        send_to: RouteGroupName,
        request: Tag::Request,
        policy: CachePolicy,
    ) -> Result<Tag::Response> {
        debug!("Invoke (cached) → group `{send_to}`");
        // A full cache hit makes no provider call: it must not wait for quota or
        // consume any. Check before admitting so a hot cache stays unbounded.
        if let Some(cache) = &self.cache
            && let Some(hit) = Tag::cache_lookup(cache, &request)
        {
            debug!("Full cache hit; quota not consumed");
            return Ok(hit);
        }

        let estimated = Tag::cont_tokens(&request);
        let d = self.acquire_for(send_to, estimated).await?;
        debug!("Resolving cache for `{}`", d.identifier());
        let rc = self.retry.read().unwrap().clone();
        let resolved = if let Some(rc) = rc {
            let cache = &self.cache;
            let d2 = d.clone();
            let r2 = request.clone();
            let attempts = Arc::new(AtomicUsize::new(0));
            retry_on_transient(&rc, || {
                let d = d2.clone();
                let r = r2.clone();
                let attempts = Arc::clone(&attempts);
                async move {
                    if attempts.fetch_add(1, Ordering::Relaxed) > 0 {
                        d.acquire_rpm().await?;
                    }
                    Tag::cache_resolve(cache, d, r, policy).await
                }
            })
            .await
        } else {
            Tag::cache_resolve(&self.cache, d.clone(), request, policy).await
        };
        let (response, executed) = resolved?;
        if executed {
            d.record_usage(estimated, Tag::total_response_tokens(&response))
                .await;
        }
        Ok(response)
    }
}

impl<Tag: ModelTypeTag> Default for Router<Tag> {
    fn default() -> Self {
        Self {
            cache: None,
            providers: DashMap::default(),
            groups: DashMap::default(),
            retry: std::sync::RwLock::new(None),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::deployment::Deployment;
    use crate::model::{CompletionModel, CompletionRequest, EmbeddingModel, EmbeddingRequest};
    use crate::models::dummy::DummyModel;
    use crate::provider::dummy::DummyProvider;
    use crate::{RankingResponse, RerankerModel, RerankerRequest, Usage};

    #[tokio::test]
    async fn test_router_reranker_with_dummy() {
        let router = Router::<RerankerTag>::default();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        let model = DummyModel::new("reranker".to_string(), provider)
            .with_reranker_responses(vec![vec![(0, 0.95), (2, 0.87), (1, 0.72)]]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn RerankerModel>);
        router.add_deployment("rank".into(), deployment).unwrap();

        let request = RerankerRequest {
            query: "What is Rust?".to_string(),
            documents: vec![
                "Rust is a systems language".to_string(),
                "Python is scripting".to_string(),
                "Rust memory safety".to_string(),
            ],
        };

        let result = router.invoke_cached("rank".into(), request).await.unwrap();

        assert_eq!(result.rankings, vec![(0, 0.95), (2, 0.87), (1, 0.72)]);
    }

    #[tokio::test]
    async fn test_router_reranker_cache_hit() {
        let cache_dir = tempfile::tempdir().unwrap();
        let db_path = cache_dir.path().join("reranker-cache.db");

        let router = Router::<RerankerTag>::with_cache(&db_path).unwrap();
        // Verify PersistentCache can store and retrieve a Ranking
        {
            let cache = router.cache.as_ref().unwrap();
            let test_ranking = RankingResponse {
                rankings: vec![(0, 0.95), (1, 0.8)],
                usage: Usage::default(),
            };
            cache.set_ser("ranking_test", &test_ranking).unwrap();
            let retrieved: Option<RankingResponse> = cache.get_de("ranking_test");
            assert_eq!(
                retrieved,
                Some(test_ranking),
                "PersistentCache roundtrip failed"
            );
        }

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        // Configure only one response — cache must serve it on the second call
        let model = DummyModel::new("reranker".to_string(), provider)
            .with_reranker_responses(vec![vec![(0, 0.9)]]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn RerankerModel>);
        router.add_deployment("rank".into(), deployment).unwrap();

        let request = RerankerRequest {
            query: "q".to_string(),
            documents: vec!["doc_a".to_string(), "doc_b".to_string()],
        };

        // First call hits the model and caches the result
        let first = router
            .invoke_cached("rank".into(), request.clone())
            .await
            .unwrap();
        assert_eq!(first.rankings, vec![(0, 0.9)]);

        // Second call must return cached result (only 1 response was configured)
        let second = router.invoke_cached("rank".into(), request).await.unwrap();
        assert_eq!(first, second);
    }

    #[tokio::test]
    async fn test_embedding_sparse_cache_per_text() {
        let cache_dir = tempfile::tempdir().unwrap();
        let db_path = cache_dir.path().join("emb-cache.db");
        let router = Router::<EmbeddingTag>::with_cache(&db_path).unwrap();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        // Single response: first API call returns 2 embeddings for ["A", "B"]
        let model = DummyModel::new("embed".to_string(), provider)
            .with_embedding_responses(vec![vec![vec![0.1, 0.2, 0.3], vec![0.4, 0.5, 0.6]]]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn EmbeddingModel>);
        router.add_deployment("embed".into(), deployment).unwrap();

        // First call: uncached ["A", "B"] → hits API
        let first = router
            .invoke_cached(
                "embed".into(),
                EmbeddingRequest {
                    texts: vec!["hello".into(), "world".into()],
                    ndim: 3,
                    max_batch_emb_size: None,
                },
            )
            .await
            .unwrap();
        assert_eq!(
            first.embeddings,
            vec![vec![0.1, 0.2, 0.3], vec![0.4, 0.5, 0.6]]
        );

        // Second call: ["hello"] → cache hit, no API call (only 1 response configured)
        let second = router
            .invoke_cached(
                "embed".into(),
                EmbeddingRequest {
                    texts: vec!["hello".into()],
                    ndim: 3,
                    max_batch_emb_size: None,
                },
            )
            .await
            .unwrap();
        assert_eq!(second.embeddings, vec![vec![0.1, 0.2, 0.3]]);
    }

    #[tokio::test]
    async fn test_embedding_sparse_cache_within_batch_dedup() {
        let cache_dir = tempfile::tempdir().unwrap();
        let db_path = cache_dir.path().join("dedup-cache.db");
        let router = Router::<EmbeddingTag>::with_cache(&db_path).unwrap();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        // Two responses: API called for ["hello", "hello"] (no dedup)
        let model = DummyModel::new("embed".to_string(), provider)
            .with_embedding_responses(vec![vec![vec![0.1, 0.2, 0.3], vec![0.4, 0.5, 0.6]]]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn EmbeddingModel>);
        router.add_deployment("embed".into(), deployment).unwrap();

        // Request with duplicate text: ["hello", "hello"] → API called for both
        let result = router
            .invoke_cached(
                "embed".into(),
                EmbeddingRequest {
                    texts: vec!["hello".into(), "hello".into()],
                    ndim: 3,
                    max_batch_emb_size: None,
                },
            )
            .await
            .unwrap();

        // Returns two embeddings (no dedup — both hit the API)
        assert_eq!(result.embeddings.len(), 2);
        assert_eq!(result.embeddings[0], vec![0.1, 0.2, 0.3]);
        assert_eq!(result.embeddings[1], vec![0.4, 0.5, 0.6]);
    }

    #[tokio::test]
    async fn test_embedding_sparse_cache_mixed() {
        let cache_dir = tempfile::tempdir().unwrap();
        let db_path = cache_dir.path().join("mixed-cache.db");
        let router = Router::<EmbeddingTag>::with_cache(&db_path).unwrap();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        // Two responses: DummyModel pops LIFO, so last element is returned first
        // Index 1 (last): first call → ["A", "B"] → 2 embeddings
        // Index 0 (first): second call → ["C"] → 1 embedding
        let model = DummyModel::new("embed".to_string(), provider).with_embedding_responses(vec![
            vec![vec![0.7, 0.8, 0.9]],
            vec![vec![0.1, 0.2, 0.3], vec![0.4, 0.5, 0.6]],
        ]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn EmbeddingModel>);
        router.add_deployment("embed".into(), deployment).unwrap();

        // First call: ["A", "B"] → API call, both cached
        let first = router
            .invoke_cached(
                "embed".into(),
                EmbeddingRequest {
                    texts: vec!["A".into(), "B".into()],
                    ndim: 3,
                    max_batch_emb_size: None,
                },
            )
            .await
            .unwrap();
        assert_eq!(
            first.embeddings,
            vec![vec![0.1, 0.2, 0.3], vec![0.4, 0.5, 0.6]]
        );

        // Second call: ["A", "C"] → "A" cached, "C" uncached → only API call for "C"
        let second = router
            .invoke_cached(
                "embed".into(),
                EmbeddingRequest {
                    texts: vec!["A".into(), "C".into()],
                    ndim: 3,
                    max_batch_emb_size: None,
                },
            )
            .await
            .unwrap();
        assert_eq!(
            second.embeddings,
            vec![vec![0.1, 0.2, 0.3], vec![0.7, 0.8, 0.9]]
        );
    }

    #[tokio::test]
    async fn test_embedding_sparse_cache_no_cache_bypass() {
        let cache_dir = tempfile::tempdir().unwrap();
        let db_path = cache_dir.path().join("nocache-cache.db");
        let router = Router::<EmbeddingTag>::with_cache(&db_path).unwrap();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        // Two responses: DummyModel pops LIFO, so last element is returned first
        let model = DummyModel::new("embed".to_string(), provider)
            .with_embedding_responses(vec![vec![vec![0.7, 0.8, 0.9]], vec![vec![0.1, 0.2, 0.3]]]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn EmbeddingModel>);
        router.add_deployment("embed".into(), deployment).unwrap();

        // First call with no_cache=true → bypasses cache, calls API
        let first = router
            .invoke(
                "embed".into(),
                EmbeddingRequest {
                    texts: vec!["hello".into()],
                    ndim: 3,
                    max_batch_emb_size: None,
                },
                CachePolicy::REFRESH,
            )
            .await
            .unwrap();
        assert_eq!(first.embeddings, vec![vec![0.1, 0.2, 0.3]]);

        // Second call with no_cache=false → cache HIT (invoke_fresh wrote to cache)
        let second = router
            .invoke(
                "embed".into(),
                EmbeddingRequest {
                    texts: vec!["hello".into()],
                    ndim: 3,
                    max_batch_emb_size: None,
                },
                CachePolicy::CACHED,
            )
            .await
            .unwrap();
        assert_eq!(second.embeddings, vec![vec![0.1, 0.2, 0.3]]);
    }

    #[tokio::test]
    async fn test_invoke_no_store_skips_write() {
        let cache_dir = tempfile::tempdir().unwrap();
        let db_path = cache_dir.path().join("nostore-cache.db");
        let router = Router::<EmbeddingTag>::with_cache(&db_path).unwrap();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        // Two responses: DummyModel pops LIFO, so last element is returned first
        let model = DummyModel::new("embed".to_string(), provider)
            .with_embedding_responses(vec![vec![vec![0.7, 0.8, 0.9]], vec![vec![0.1, 0.2, 0.3]]]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn EmbeddingModel>);
        router.add_deployment("embed".into(), deployment).unwrap();

        let request = || EmbeddingRequest {
            texts: vec!["volatile".into()],
            ndim: 3,
            max_batch_emb_size: None,
        };

        // no_store → returned to the caller, never persisted
        let first = router
            .invoke("embed".into(), request(), CachePolicy::NO_STORE)
            .await
            .unwrap();
        assert_eq!(first.embeddings, vec![vec![0.1, 0.2, 0.3]]);

        // A later cached call must MISS (nothing was written) and consume the next response.
        // Had no_store persisted it, this would be a hit returning [0.1, 0.2, 0.3].
        let second = router
            .invoke("embed".into(), request(), CachePolicy::CACHED)
            .await
            .unwrap();
        assert_eq!(second.embeddings, vec![vec![0.7, 0.8, 0.9]]);
    }

    #[tokio::test]
    async fn test_invoke_no_store_still_serves_hits_and_bypass_skips_them() {
        let cache_dir = tempfile::tempdir().unwrap();
        let db_path = cache_dir.path().join("nostore-hit-cache.db");
        let router = Router::<EmbeddingTag>::with_cache(&db_path).unwrap();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        // A single response: the only way to answer a second call is a cache hit
        let model = DummyModel::new("embed".to_string(), provider)
            .with_embedding_responses(vec![vec![vec![0.1, 0.2, 0.3]]]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn EmbeddingModel>);
        router.add_deployment("embed".into(), deployment).unwrap();

        let request = || EmbeddingRequest {
            texts: vec!["seed".into()],
            ndim: 3,
            max_batch_emb_size: None,
        };

        let seeded = router
            .invoke("embed".into(), request(), CachePolicy::CACHED)
            .await
            .unwrap();
        assert_eq!(seeded.embeddings, vec![vec![0.1, 0.2, 0.3]]);

        // NO_STORE still reads: the queue is drained, so only the stored entry can answer
        let hit = router
            .invoke("embed".into(), request(), CachePolicy::NO_STORE)
            .await
            .unwrap();
        assert_eq!(hit.embeddings, vec![vec![0.1, 0.2, 0.3]]);

        // BYPASS skips the read: an exhausted dummy must surface as an error, never the entry
        let bypassed = router
            .invoke("embed".into(), request(), CachePolicy::BYPASS)
            .await;
        assert!(bypassed.is_err(), "BYPASS must not serve the cached entry");
    }
    #[test]
    fn test_build_missed_batch_request_preserves_max_batch_emb_size() {
        let request = EmbeddingRequest {
            texts: vec!["A".into(), "B".into(), "C".into(), "D".into()],
            ndim: 3,
            max_batch_emb_size: Some(2),
        };
        let indices: Vec<&usize> = vec![&0, &2, &3]; // miss "A", "C", "D"
        let sub = EmbeddingTag::build_missed_batch_request(request, &indices);
        assert_eq!(
            sub.texts,
            vec!["A".to_string(), "C".to_string(), "D".to_string()]
        );
        assert_eq!(sub.ndim, 3);
        assert_eq!(sub.max_batch_emb_size, Some(2));
    }

    #[test]
    fn test_build_missed_batch_request_preserves_max_batch_emb_size_none() {
        let request = EmbeddingRequest {
            texts: vec!["A".into(), "B".into()],
            ndim: 3,
            max_batch_emb_size: None,
        };
        let indices: Vec<&usize> = vec![&0];
        let sub = EmbeddingTag::build_missed_batch_request(request, &indices);
        assert_eq!(sub.max_batch_emb_size, None);
    }

    #[tokio::test]
    async fn test_retry_succeeds_first_try() {
        let config = RetryConfig {
            max_retries: 3,
            initial_backoff_ms: 1,
            max_backoff_ms: 10,
            backoff_multiplier: 2.0,
        };
        let result = retry_on_transient(&config, || async { Ok::<_, ThrydError>(42) }).await;
        assert_eq!(result.unwrap(), 42);
    }

    #[tokio::test]
    async fn test_retry_succeeds_after_transient_failures() {
        let config = RetryConfig {
            max_retries: 3,
            initial_backoff_ms: 1,
            max_backoff_ms: 10,
            backoff_multiplier: 2.0,
        };
        let attempts = std::sync::atomic::AtomicU32::new(0);
        let result = retry_on_transient(&config, || {
            let n = attempts.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            async move {
                if n < 2 {
                    Err(ThrydError::Timeout(5000))
                } else {
                    Ok("success")
                }
            }
        })
        .await;
        assert_eq!(result.unwrap(), "success");
        assert_eq!(attempts.load(std::sync::atomic::Ordering::SeqCst), 3);
    }

    #[tokio::test]
    async fn test_retry_fails_on_non_transient_error() {
        let config = RetryConfig {
            max_retries: 3,
            initial_backoff_ms: 1,
            max_backoff_ms: 10,
            backoff_multiplier: 2.0,
        };
        let attempts = std::sync::atomic::AtomicU32::new(0);
        let result: std::result::Result<(), _> = retry_on_transient(&config, || {
            attempts.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            async { Err(ThrydError::Router("bad group".into())) }
        })
        .await;
        assert!(result.is_err());
        // Non-transient error → fail immediately, no retry
        assert_eq!(attempts.load(std::sync::atomic::Ordering::SeqCst), 1);
    }

    #[tokio::test]
    async fn test_retry_exhausted_returns_last_error() {
        let config = RetryConfig {
            max_retries: 2,
            initial_backoff_ms: 1,
            max_backoff_ms: 10,
            backoff_multiplier: 2.0,
        };
        let attempts = std::sync::atomic::AtomicU32::new(0);
        let result: std::result::Result<(), _> = retry_on_transient(&config, || {
            attempts.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            async { Err(ThrydError::Timeout(1000)) }
        })
        .await;
        assert!(result.is_err());
        // 1 initial + 2 retries = 3 total attempts
        assert_eq!(attempts.load(std::sync::atomic::Ordering::SeqCst), 3);
    }

    #[tokio::test]
    async fn test_retry_respects_rate_limit_wait_time() {
        let config = RetryConfig {
            max_retries: 1,
            initial_backoff_ms: 1,
            max_backoff_ms: 10,
            backoff_multiplier: 2.0,
        };
        let start = std::time::Instant::now();
        let result: std::result::Result<(), _> = retry_on_transient(&config, || async {
            Err(ThrydError::RateLimitExceeded { wait_time_ms: 50 })
        })
        .await;
        assert!(result.is_err());
        // Should have waited at least 50ms (the rate limit floor), not just 1ms (initial backoff)
        assert!(start.elapsed() >= std::time::Duration::from_millis(45));
    }

    #[tokio::test]
    async fn test_retry_api_error_5xx_is_transient() {
        let config = RetryConfig {
            max_retries: 1,
            initial_backoff_ms: 1,
            max_backoff_ms: 10,
            backoff_multiplier: 2.0,
        };
        let attempts = std::sync::atomic::AtomicU32::new(0);
        let result = retry_on_transient(&config, || {
            let n = attempts.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            async move {
                if n == 0 {
                    Err(ThrydError::ApiError {
                        status: 503,
                        body: "Service Unavailable".into(),
                    })
                } else {
                    Ok("recovered")
                }
            }
        })
        .await;
        assert_eq!(result.unwrap(), "recovered");
        assert_eq!(attempts.load(std::sync::atomic::Ordering::SeqCst), 2);
    }

    #[tokio::test]
    async fn test_retry_api_error_400_is_not_transient() {
        let config = RetryConfig {
            max_retries: 3,
            initial_backoff_ms: 1,
            max_backoff_ms: 10,
            backoff_multiplier: 2.0,
        };
        let attempts = std::sync::atomic::AtomicU32::new(0);
        let result: std::result::Result<(), _> = retry_on_transient(&config, || {
            attempts.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            async {
                Err(ThrydError::ApiError {
                    status: 400,
                    body: "Bad Request".into(),
                })
            }
        })
        .await;
        assert!(result.is_err());
        // 400 is not transient → fail immediately
        assert_eq!(attempts.load(std::sync::atomic::Ordering::SeqCst), 1);
    }

    #[tokio::test]
    async fn test_retry_integration_invoke_fresh_with_transient_errors() {
        let router = Router::<CompletionTag>::default().with_retry(RetryConfig {
            max_retries: 2,
            initial_backoff_ms: 1,
            max_backoff_ms: 10,
            backoff_multiplier: 2.0,
        });

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        // LIFO: errors popped first (last-in first-out)
        // Queue: [timeout_err, timeout_err, "ok"] → "ok" is popped last (first call), errors first
        // Actually LIFO means last element returned first.
        // We want: call 1 → timeout, call 2 → timeout, call 3 → "ok"
        // So push: ["ok", timeout, timeout] → pop order: timeout, timeout, "ok"
        let model = DummyModel::new("retry-test".to_string(), provider)
            .with_completion_errors(vec![ThrydError::Timeout(1000), ThrydError::Timeout(1000)])
            .with_completion_responses(vec!["recovered".to_string()]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn CompletionModel>);
        router.add_deployment("test".into(), deployment).unwrap();

        let result = router
            .invoke_fresh(
                "test".into(),
                CompletionRequest {
                    message: "hello".into(),
                    ..Default::default()
                },
            )
            .await
            .unwrap();

        assert_eq!(result.content, "recovered");
    }

    #[tokio::test]
    async fn test_retry_integration_invoke_cached_with_transient_errors() {
        let router = Router::<CompletionTag>::default().with_retry(RetryConfig {
            max_retries: 2,
            initial_backoff_ms: 1,
            max_backoff_ms: 10,
            backoff_multiplier: 2.0,
        });

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        let model = DummyModel::new("retry-cached-test".to_string(), provider)
            .with_completion_errors(vec![ThrydError::ApiError {
                status: 503,
                body: "Service Unavailable".into(),
            }])
            .with_completion_responses(vec!["ok".to_string()]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn CompletionModel>);
        router.add_deployment("test".into(), deployment).unwrap();

        let result = router
            .invoke_cached(
                "test".into(),
                CompletionRequest {
                    message: "hello".into(),
                    ..Default::default()
                },
            )
            .await
            .unwrap();

        assert_eq!(result.content, "ok");
    }

    /// An empty completion is a degenerate result: it must be returned to the
    /// caller but never cached. The dummy model carries exactly ONE response,
    /// so a cache hit on the second call would prove the empty payload got
    /// stored; the model exhausting proves the second call re-executed.
    #[tokio::test]
    async fn test_empty_completion_content_is_not_cached() {
        let cache_dir = tempfile::tempdir().unwrap();
        let db_path = cache_dir.path().join("empty-content-cache.db");
        let router = Router::<CompletionTag>::with_cache(&db_path).unwrap();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        let model = DummyModel::new("empty-content-test".to_string(), provider)
            .with_completion_responses(vec![String::new()]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn CompletionModel>);
        router.add_deployment("test".into(), deployment).unwrap();

        let request = CompletionRequest {
            message: "hello".into(),
            ..Default::default()
        };

        let first = router
            .invoke_cached("test".into(), request.clone())
            .await
            .unwrap();
        assert!(first.content.is_empty());

        let second = router.invoke_cached("test".into(), request).await;
        assert!(
            second.is_err(),
            "empty content was cached; second call served {second:?}"
        );
    }

    /// Control for the test above: non-empty content IS cached — the second
    /// call succeeds from the cache even though the dummy queue is exhausted.
    #[tokio::test]
    async fn test_nonempty_completion_content_is_cached() {
        let cache_dir = tempfile::tempdir().unwrap();
        let db_path = cache_dir.path().join("nonempty-content-cache.db");
        let router = Router::<CompletionTag>::with_cache(&db_path).unwrap();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        let model = DummyModel::new("nonempty-content-test".to_string(), provider)
            .with_completion_responses(vec!["ok".to_string()]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn CompletionModel>);
        router.add_deployment("test".into(), deployment).unwrap();

        let request = CompletionRequest {
            message: "hello".into(),
            ..Default::default()
        };

        let first = router
            .invoke_cached("test".into(), request.clone())
            .await
            .unwrap();
        assert_eq!(first.content, "ok");

        let second = router.invoke_cached("test".into(), request).await.unwrap();
        assert_eq!(second.content, "ok");
    }

    #[tokio::test]
    async fn test_retry_integration_disabled_by_default() {
        // Router without retry → transient errors propagate immediately
        let router = Router::<CompletionTag>::default();

        let provider = Arc::new(DummyProvider::default());
        router.add_or_update_provider(provider.clone());

        let model = DummyModel::new("no-retry".to_string(), provider)
            .with_completion_errors(vec![ThrydError::Timeout(1000)])
            .with_completion_responses(vec!["ok".to_string()]);

        let deployment = Deployment::new(Box::new(model) as Box<dyn CompletionModel>);
        router.add_deployment("test".into(), deployment).unwrap();

        let result = router
            .invoke_fresh(
                "test".into(),
                CompletionRequest {
                    message: "hello".into(),
                    ..Default::default()
                },
            )
            .await;

        // Should fail immediately — no retry configured
        assert!(result.is_err());
        assert!(matches!(result.unwrap_err(), ThrydError::Timeout(1000)));
    }
}
