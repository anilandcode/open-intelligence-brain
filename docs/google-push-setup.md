# Google push setup

Google push is optional. Calendar and Drive watches are started per sync job
from **Connectors → Instant updates**. Set `BRAIN_PUBLIC_BASE_URL` to the
service's publicly reachable HTTPS base URL so Google can call
`/api/v1/triggers/google/notify`. Push notifications only queue the existing
sync job; the worker still fetches through the normal governed path. Scheduled
polling remains the fallback.

Gmail push additionally requires Cloud Pub/Sub:

1. Create a Pub/Sub topic and set `BRAIN_GOOGLE_PUBSUB_TOPIC` to
   `projects/<project>/topics/<topic>`.
2. Grant `gmail-api-push@system.gserviceaccount.com` the **Pub/Sub Publisher**
   role on that topic.
3. Create a push subscription targeting
   `https://<public-host>/api/v1/triggers/google/pubsub`. Enable authenticated
   push delivery with an OIDC service account and configure its audience.
4. Set `BRAIN_GOOGLE_PUBSUB_AUDIENCE` to that same audience and
   `BRAIN_GOOGLE_PUBSUB_SERVICE_ACCOUNT` to the service-account email used by
   the subscription.

The Gmail Instant updates control stays disabled until all three settings are
present. Nothing subscribes or starts a watch until an owner explicitly enables
push for a sync job.
