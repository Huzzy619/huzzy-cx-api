#!/usr/bin/env bash
# Seed Lago billable metrics + default plan for Kora (S13).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck disable=SC1091
[[ -f "$ROOT/.env" ]] && set -a && source "$ROOT/.env" && set +a

API_URL="${LAGO_API_URL:-http://localhost:3000}"
API_KEY="${LAGO_API_KEY:-${LAGO_ORG_API_KEY:-}}"
PLAN_CODE="${LAGO_PLAN_CODE:-kora_default}"

if [[ -z "$API_KEY" ]]; then
  echo "Set LAGO_API_KEY (or LAGO_ORG_API_KEY) in deploy/lago/.env" >&2
  exit 1
fi

auth=(-H "Authorization: Bearer ${API_KEY}" -H "Content-Type: application/json")

create_metric() {
  local code="$1" name="$2" agg="$3" field="${4:-}"
  local body
  if [[ -n "$field" ]]; then
    body=$(jq -n --arg code "$code" --arg name "$name" --arg agg "$agg" --arg field "$field" \
      '{billable_metric:{name:$name,code:$code,aggregation_type:$agg,field_name:$field}}')
  else
    body=$(jq -n --arg code "$code" --arg name "$name" --arg agg "$agg" \
      '{billable_metric:{name:$name,code:$code,aggregation_type:$agg}}')
  fi
  echo "metric $code"
  curl -fsS -X POST "${API_URL}/api/v1/billable_metrics" "${auth[@]}" -d "$body" >/dev/null \
    || echo "  (may already exist)"
}

create_metric seat "Seats" unique_count_agg seat_id
create_metric telephony_minute "Telephony minutes" sum_agg minutes
create_metric whatsapp_conversation "WhatsApp conversations" count_agg
create_metric stt_second "STT seconds" sum_agg seconds
create_metric llm_token "LLM tokens" sum_agg tokens
create_metric cloud_sim_text_run "Cloud sim text runs" count_agg
create_metric cloud_sim_audio_run "Cloud sim audio runs" count_agg

echo "plan $PLAN_CODE"
curl -fsS -X POST "${API_URL}/api/v1/plans" "${auth[@]}" -d "$(jq -n \
  --arg code "$PLAN_CODE" \
  '{
    plan: {
      name: "Kora default",
      code: $code,
      interval: "monthly",
      amount_cents: 0,
      amount_currency: "NGN",
      pay_in_advance: false,
      charges: [
        {billable_metric_code:"telephony_minute",charge_model:"standard",properties:{amount:"1"}},
        {billable_metric_code:"whatsapp_conversation",charge_model:"standard",properties:{amount:"1"}},
        {billable_metric_code:"stt_second",charge_model:"standard",properties:{amount:"0.01"}},
        {billable_metric_code:"llm_token",charge_model:"standard",properties:{amount:"0.001"}},
        {billable_metric_code:"cloud_sim_text_run",charge_model:"standard",properties:{amount:"25"}},
        {billable_metric_code:"cloud_sim_audio_run",charge_model:"standard",properties:{amount:"80"}},
        {billable_metric_code:"seat",charge_model:"standard",properties:{amount:"0"}}
      ]
    }
  }')" >/dev/null || echo "  (may already exist)"

echo "Seed complete."
