# Product Direction: Turkmenistan VMS

**Status:** Initial direction recorded from owner input. This is a product decision note, not an implementation claim.

## Product goal

Build a commercial video-management product for customers across Turkmenistan, from shops and offices to industrial and government sites. Frigate is a starting codebase, not an enterprise-ready Milestone replacement by itself.

## Deployment boundary

- Each customer/site owns and operates its own NVR installation and video storage.
- Camera streams and recordings stay at that customer/site by default.
- An optional fleet console may manage enrolled device inventory, software versions, availability, and health summaries.
- The fleet console must not receive raw video or camera credentials by default. Any future remote viewing must be separately authorized, tenant-scoped, audited, and configurable by the customer.
- A customer's users, cameras, recordings, and access policies must not be visible to another customer.

## Suggested first product slice

Start with a sellable, supportable edge appliance for one site. Validate camera onboarding, continuous recording, event search, export, retention, backup/restore, updates, and recovery after network or power loss. Add central fleet management only after the site appliance is reliable.

## Production requirements to validate

- Per-customer isolation, least-privilege roles, strong authentication, and audit history for viewing/exporting footage.
- Clear retention settings, deletion behavior, privacy masks, and customer-controlled exports.
- Offline operation at the site; loss of Internet must not stop local recording or local administration.
- Documented hardware profiles, camera compatibility, storage sizing, upgrade/rollback, monitoring, and support process.
- Local legal review before deployments involving public spaces, prisons, or government facilities; determine applicable rules for video capture, notice, access, retention, and disclosure.

## Branding and licensing

The source repository states that its code is MIT-licensed, while the Frigate name and logo are separate trademarks. Before commercial distribution, select a distinct product name and remove Frigate branding. Preserve the required MIT copyright and license notices.

## Open decisions

- First pilot customer type, camera count, retention target, and budget.
- UI languages and who will review Turkmen translations.
- Hardware appliance profile and Linux deployment host.
- Product name and commercial support/warranty model.
- Whether/how a future central fleet console will be hosted and administered.

## Current local constraints

The Windows development machine can build the web UI, but the full NVR needs a Linux container runtime. Docker Desktop currently cannot start because its WSL distribution query times out. The available Python is 3.14 while the repository development instructions specify Python 3.11. No Qwen CLI or local Qwen model has been detected in this environment.
