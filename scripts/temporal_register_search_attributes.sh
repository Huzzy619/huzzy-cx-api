#!/usr/bin/env sh
# Register Kora's custom search attributes on a Temporal namespace.
#
# Local dev registers these through `start-dev --search-attribute` in
# docker-compose.yml, and k8s through the job in deploy/k8s/base/infra/temporal.yaml.
# A managed namespace (Temporal Cloud) needs them created once, with this script.
#
#   Self-hosted:   TEMPORAL_ADDRESS=host:7233 TEMPORAL_NAMESPACE=default ./scripts/temporal_register_search_attributes.sh
#   Temporal Cloud: TEMPORAL_CLOUD=1 TEMPORAL_NAMESPACE=ns.acct ./scripts/temporal_register_search_attributes.sh
#                   (needs `tcld login` first; tcld manages Cloud namespaces)
#
# Keep this list in step with the `--search-attribute` flags in docker-compose.yml.
set -eu

ATTRIBUTES="OrganisationId InteractionId CorrelationId WorkflowKind DagVersionId CampaignId"
NAMESPACE="${TEMPORAL_NAMESPACE:-default}"

for name in $ATTRIBUTES; do
  if [ "${TEMPORAL_CLOUD:-}" = "1" ]; then
    tcld namespace search-attributes add --namespace "$NAMESPACE" --search-attribute "$name=Keyword" || true
  else
    temporal operator search-attribute create \
      --address "${TEMPORAL_ADDRESS:-localhost:7233}" \
      --namespace "$NAMESPACE" \
      --name "$name" --type Keyword || true
  fi
done
echo "Search attributes registered on $NAMESPACE: $ATTRIBUTES"
