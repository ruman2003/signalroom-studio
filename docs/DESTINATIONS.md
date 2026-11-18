# Publishing, measurement and editorial experiments

The distribution worker advances durable intents for an owner-approved render. Development starts in draft mode. Transport tests exercise the provider protocols with simulated responses; real-account acceptance requires the operator's own approved account and a verified remote receipt.

## Authorize a destination

1. Enable the YouTube Data and Analytics APIs in the owner's Google Cloud project, or configure Business Login for Instagram for a professional Instagram account. Register the exact HTTPS redirect URI. Use a private redirect page without analytics or query-string logging. The operator CLI takes the complete returned URL via a hidden prompt and validates its state and origin.
2. Set the expected account ID, client ID, client secret, redirect URI and OAuth file path using the corresponding variables in the environment example. Create a private, persistent, writable secrets directory outside the repository and media origin. Mount it into the distribution worker. Set Unix directory permissions to 0700 or restrict the Windows ACL to the service owner. The OAuth client writes a 0600 grant atomically on Unix. Keep the token file, temporary siblings, lock files and backups private.
3. From the environment that will store the grant, run the appropriate command. The operator opens the provider consent screen. The CLI verifies the returned account identity and stores the renewable grant. A directly injected access token is also supported and takes precedence over the file. When using a direct token, the operator is responsible for rotation.

```sh
python -m studio.distribution_auth youtube
python -m studio.distribution_auth instagram
```

Google uses offline consent, PKCE, an authorization code, the upload and read-only YouTube scopes, and read-only Analytics. A worker refreshes the grant before expiry. [Google OAuth for YouTube](https://developers.google.com/youtube/data/guides/authentication) and [Analytics authorization](https://developers.google.com/youtube/reporting/guides/authorization/server-side-web-apps).

Instagram exchanges the short-lived token for a long-lived token and refreshes it on use when less than seven days remain. An expired grant requires renewed owner consent. Meta's changelog names `instagram_business_content_publishing` while the Business Login guide demonstrates `instagram_business_content_publish`. Set `INSTAGRAM_APPROVED_SCOPES` to the permission names actually granted by the app dashboard, including `instagram_business_basic` and authorized insights access where needed. The client checks the token against `graph.instagram.com`; the provider determines which operations the account may perform. [Meta changelog](https://developers.facebook.com/docs/instagram/platform/instagram-api/changelog/) and [Business Login for Instagram](https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/business-login/).

## Pilot publication

- Select a licensed source with explicit destination permission. Review the actual rendered clip and approve its current revision. Use `APPROVAL_MODE=HUMAN_APPROVAL` for delivery. Choose a private YouTube test first. Subsequent public YouTube delivery requires proof of a processed private upload under that account.
- For Instagram, configure `INSTAGRAM_MEDIA_ORIGIN=https://your-studio-domain/delivery` and the same 32-character-or-longer random `MEDIA_DELIVERY_SECRET` on the API and distribution service. Production supplies a one-hour signed URL bound to the intent and approved SHA-256. The media route checks current source permission, job approval and content hash. Suppress query strings in access logs. An independently operated origin can instead serve the exact immutable `/<sha256>.mp4` object under a different base path.
- Public delivery requires both explicit public visibility and `PUBLIC_POSTS_ENABLED=true`. Instagram Reels have no private test mode in this adapter. Use an authorized test account and explicit permission for a public account test.
- Schedule a destination intent using the approved revision. Account and platform identity, file digest, source permission, review and dispatch switches are checked at delivery. The local limits `PUBLISH_MAX_PER_ACCOUNT_HOUR` and `PUBLISH_MAX_PER_ACCOUNT_DAY` govern the studio's cadence. Platform limits apply separately. IG reads the actual account publishing-limit response before creating and publishing the Reel.
- Use the studio publishing pause action to close the gate. Reopen the gate through the owner resume action. In-flight remote requests may already have reached a provider at the moment of a pause.

YouTube saves the resumable session before transferring media, asks the provider which bytes it has, sends bounded chunks, then reads video identity, ownership, processing and visibility. Instagram saves the container ID, waits for FINISHED and checkpoints the publish dispatch before sending it. A returned ID is verified by reading the resulting owner's Reel. [YouTube resumable protocol](https://developers.google.com/youtube/data/guides/using_resumable_upload_protocol), [YouTube processing checks](https://developers.google.com/youtube/data/guides/implementation/videos), [Instagram publishing limits](https://developers.facebook.com/docs/graph-api/reference/shadow-ig-user/content_publishing_limit/) and [Instagram media reference](https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/v21.0/).

| Outbox state | Operator action |
|---|---|
| NEEDS_AUTH | Renew the correct account's grant and retry the existing intent. |
| BLOCKED | Read the recorded reason. Restore valid rights, account configuration, quota, or approval as appropriate. |
| PENDING | Wait for chunk transfer, cadence, platform processing, or proof. |
| RECONCILE | Inspect the saved session/container/receipt with the platform owner. Retry an existing resumable session or known media receipt through the owner retry action. An IG publish timeout with no media ID stays parked to prevent a duplicate. |
| VERIFIED | Inspect the remote media ID, owner and visibility or product proof. Keep the intent for audit. |

The resumable session handle and signed URLs are confidential. The dashboard exposes a redacted subset. Back up the database as secret-bearing material. The APIs are exercised under a lease. External outages cannot guarantee exactly-once remote publication.

## Analytics and feedback

Verified media gets snapshots when it reaches 1, 6, 24, 72, 168 and 336 hours. After a long worker outage the next observation records its actual age. The ledger deduplicates each intent/window. If the provider omits publication time, the worker schedules from verification time, records unknown age and excludes the snapshot from exposure-matched experiments. YouTube public counts and Analytics reporting-period measures retain separate API versions and units. Instagram retrieves metric availability per field. Missing data remains null. [YouTube metrics](https://developers.google.com/youtube/analytics/metrics) and [Meta insights endpoints](https://developers.facebook.com/docs/insights/references).

Run the experiment CLI in the studio environment. Production commands request the dashboard owner token interactively. These read-only commands work on an empty studio.

```sh
python -m studio.learning_ops --help
python -m studio.learning_ops list
```

Register a hypothesis, choose a single platform metric, exposure window and two supported layouts, then freeze all holdout creator labels. Enroll authorized jobs with creator, language, story and posting-period labels before queuing them for publication. Label criteria should be fixed before considering results. The first evaluation compares explicitly reviewed fit and dual-view policies. The adapter joins these labels to actual approved edit layouts and collected snapshots.

```sh
python -m studio.learning_ops register --hypothesis "A full-frame layout preserves HUD visibility" --platform youtube --metric viewCount --window 24 --champion-layout dual_view --challenger-layout fit --holdout-creator CREATOR_ID
python -m studio.learning_ops enroll STUDY_ID JOB_ID --creator CREATOR_ID --language hi --story-type driving --period evening
python -m studio.learning_ops evaluate STUDY_ID
python -m studio.learning_ops start STUDY_ID --percent 10
python -m studio.learning_ops promote STUDY_ID
python -m studio.learning_ops rollback STUDY_ID --reason "Reviewers observed a HUD regression"
```

Supply one `--holdout-creator` option per frozen creator. Each matched cell needs at least three distinct events per policy. Positive results require at least six independent creators per split and a positive lower bound for the 95% sign interval of median creator-relative improvement in both evaluation and holdout. Source, platform account, story, game, language, age, duration and period determine the matched cohorts. An incomplete enrolled corpus or failed technical review blocks rollout. Audience evidence remains observational.

The owner may start a 1–20% canary for newly assigned jobs. Assignment is deterministic across retries. Explicit reviewer layout overrides take precedence. A separate set of canary-enrolled outcomes is required for promotion. The current serving policy and rollback pointer persist in the database and every transition creates an audit event. This pilot controls only the fit/dual-view layout. Paid services, publishing rights and independent QC gates are outside the experiment's control.

## Verification

```sh
python -m unittest discover -s tests -p "test_distribution*.py" -v
python -m unittest discover -s tests -p "test_learning*.py" -v
```

The offline suite exercises partial YouTube upload, lost responses, expired sessions, duplicate intents, account mismatch, permission revocation, missing quota, IG publish interruption, receipt verification, token rotation, signed delivery, metric nulls, immutable cohort labels, disjoint holdouts, canary selection, promotion and rollback. Complete a private YouTube account test, a permitted Instagram publication, a measured audience cohort and an operator-reviewed rollout on real data before marking the respective production gates verified.
