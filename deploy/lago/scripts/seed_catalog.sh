#!/usr/bin/env bash
# Seed Kora plan pricing, seat charges, usage metrics, and entitlements.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -f "$ROOT/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
fi

API_URL="${LAGO_API_URL:-http://localhost:3010}"
API_URL="${API_URL%/}"
API_KEY="${LAGO_API_KEY:-${LAGO_ORG_API_KEY:-}}"
DEFAULT_PLAN_CODE="${LAGO_PLAN_CODE:-kora_default}"

if [[ -z "$API_KEY" ]]; then
  echo "Set LAGO_API_KEY (or LAGO_ORG_API_KEY) in deploy/lago/.env" >&2
  exit 1
fi

auth=(-H "Authorization: Bearer ${API_KEY}" -H "Content-Type: application/json")

request() {
  local method="$1" path="$2" body="${3:-}" result status response
  if [[ -n "$body" ]]; then
    result="$(curl -sS -X "$method" "${API_URL}/api/v1${path}" \
      "${auth[@]}" -d "$body" -w '\n%{http_code}')"
  else
    result="$(curl -sS -X "$method" "${API_URL}/api/v1${path}" \
      "${auth[@]}" -w '\n%{http_code}')"
  fi
  status="${result##*$'\n'}"
  response="${result%$'\n'*}"
  if (( status < 200 || status >= 300 )); then
    printf 'Lago %s %s failed (HTTP %s): %s\n' \
      "$method" "$path" "$status" "$response" >&2
    return 1
  fi
  printf '%s' "$response"
}

exists() {
  curl -fsS -o /dev/null "${API_URL}/api/v1$1" "${auth[@]}" 2>/dev/null
}

upsert() {
  local collection="$1" resource="$2" body="$3"
  if exists "$resource"; then
    request PUT "$resource" "$body" >/dev/null
  else
    request POST "$collection" "$body" >/dev/null
  fi
}

create_metric() {
  local code="$1" name="$2" aggregation="$3" field="${4:-}"
  local body
  if [[ -n "$field" ]]; then
    body="$(jq -n --arg code "$code" --arg name "$name" \
      --arg aggregation "$aggregation" --arg field "$field" \
      '{billable_metric:{name:$name,code:$code,aggregation_type:$aggregation,field_name:$field}}')"
  else
    body="$(jq -n --arg code "$code" --arg name "$name" \
      --arg aggregation "$aggregation" \
      '{billable_metric:{name:$name,code:$code,aggregation_type:$aggregation}}')"
  fi
  upsert "/billable_metrics" "/billable_metrics/${code}" "$body"
}

metric_id() {
  request GET "/billable_metrics/$1" | jq -er '.billable_metric.lago_id'
}

upsert_feature() {
  local code="$1" name="$2" body="$3"
  upsert "/features" "/features/${code}" "$body"
}

upsert_plan() {
  local code="$1" name="$2" interval="$3" amount_cents="$4"
  local bill_fixed_monthly="$5" body
  body="$(jq -n --arg code "$code" --arg name "$name" \
    --arg interval "$interval" --argjson amount "$amount_cents" \
    --argjson bill_fixed_monthly "$bill_fixed_monthly" \
    '{plan:{code:$code,name:$name,interval:$interval,amount_cents:$amount,
      amount_currency:"NGN",pay_in_advance:false,
      bill_fixed_charges_monthly:$bill_fixed_monthly}}')"
  upsert "/plans" "/plans/${code}" "$body"
}

upsert_seat_add_on() {
  local plan_code="$1" plan_name="$2" seat_amount="$3"
  local add_on_amount_cents=$((seat_amount * 100))
  local code="kora_seat_fee_${plan_code#kora_}" body response id
  if (( add_on_amount_cents == 0 )); then
    add_on_amount_cents=1
  fi
  body="$(jq -n --arg code "$code" --arg name "${plan_name} active seat" \
    --argjson amount "$add_on_amount_cents" \
    '{add_on:{code:$code,name:$name,amount_cents:$amount,amount_currency:"NGN"}}')"
  upsert "/add_ons" "/add_ons/${code}" "$body"
  response="$(request GET "/add_ons/${code}")"
  id="$(jq -er '.add_on.lago_id' <<<"$response")"
  body="$(jq -n --arg id "$id" --arg code "kora_agent_seats" \
    --arg name "${plan_name} active seats" --argjson amount "$seat_amount" \
    '{fixed_charge:{add_on_id:$id,code:$code,charge_model:"standard",
      invoice_display_name:$name,units:1,properties:{amount:($amount|tostring)},
      pay_in_advance:false,prorated:false}}')"
  upsert "/plans/${plan_code}/fixed_charges" \
    "/plans/${plan_code}/fixed_charges/kora_agent_seats" "$body"
}

upsert_usage_charges() {
  local plan_code="$1"
  local code metric
  for code in telephony_minute whatsapp_conversation stt_second llm_token \
    cloud_sim_text_run cloud_sim_audio_run whatsapp_voice_call; do
    metric="$(metric_id "$code")"
    body="$(jq -n --arg code "$code" --arg metric "$metric" \
      '{charge:{code:$code,billable_metric_id:$metric,charge_model:"standard",
        properties:{amount:"0"}}}')"
    upsert "/plans/${plan_code}/charges" \
      "/plans/${plan_code}/charges/${code}" "$body"
  done
}

set_entitlements() {
  local plan_code="$1" max_seats="$2" whatsapp="$3" all_channels="$4"
  local developer_api="$5" webhooks="$6" entitlements
  entitlements="$(jq -n --argjson max_seats "$max_seats" \
    --argjson whatsapp "$whatsapp" --argjson all_channels "$all_channels" \
    --argjson developer_api "$developer_api" --argjson webhooks "$webhooks" \
    '{entitlements:{
      kora_workspace:{max_seats:$max_seats},
      kora_capabilities:{standard_workflows:true,whatsapp_messaging:$whatsapp,all_channels:$all_channels},
      kora_developer:{api_keys:$developer_api,webhooks:$webhooks}
    }}')"
  request PATCH "/plans/${plan_code}/entitlements" "$entitlements" >/dev/null
}

echo "Checking Lago API at ${API_URL}"
request GET "/plans?per_page=1" >/dev/null

create_metric seat "Seats" unique_count_agg seat_id
create_metric telephony_minute "Telephony minutes" sum_agg minutes
create_metric whatsapp_conversation "WhatsApp conversations" count_agg
create_metric stt_second "STT seconds" sum_agg seconds
create_metric llm_token "LLM tokens" sum_agg tokens
create_metric cloud_sim_text_run "Cloud sim text runs" count_agg
create_metric cloud_sim_audio_run "Cloud sim audio runs" count_agg
create_metric whatsapp_voice_call "WhatsApp Voice calls" count_agg

upsert_feature "kora_workspace" "Kora workspace" \
  "$(jq -n '{feature:{code:"kora_workspace",name:"Kora workspace",
    privileges:[{code:"max_seats",name:"Maximum active seats",value_type:"integer"}]}}')"
upsert_feature "kora_capabilities" "Kora capabilities" \
  "$(jq -n '{feature:{code:"kora_capabilities",name:"Kora capabilities",
    privileges:[{code:"standard_workflows",value_type:"boolean"},
      {code:"whatsapp_messaging",value_type:"boolean"},
      {code:"all_channels",value_type:"boolean"}]}}')"
upsert_feature "kora_developer" "Kora developer features" \
  "$(jq -n '{feature:{code:"kora_developer",name:"Kora developer features",
    privileges:[{code:"api_keys",value_type:"boolean"},
      {code:"webhooks",value_type:"boolean"}]}}')"

plans=(
  "${DEFAULT_PLAN_CODE}|Free workspace|monthly|0|0|1|false|false|false|false"
  "kora_starter_monthly|Starter|monthly|45000|38000|10|true|false|false|false"
  "kora_starter_yearly|Starter|yearly|456000|32000|10|true|false|false|false"
  "kora_business_monthly|Business|monthly|78000|38000|50|true|true|true|true"
  "kora_business_yearly|Business|yearly|792000|32000|50|true|true|true|true"
  "kora_enterprise_monthly|Enterprise|monthly|120000|38000|1000000|true|true|true|true"
  "kora_enterprise_yearly|Enterprise|yearly|1224000|32000|1000000|true|true|true|true"
)

for row in "${plans[@]}"; do
  IFS='|' read -r code name interval workspace_amount seat_amount max_seats \
    whatsapp all_channels developer_api webhooks <<<"$row"
  bill_fixed_monthly=false
  [[ "$interval" == "yearly" ]] && bill_fixed_monthly=true
  echo "Seeding ${code}"
  upsert_plan "$code" "$name" "$interval" \
    "$((workspace_amount * 100))" "$bill_fixed_monthly"
  upsert_seat_add_on "$code" "$name" "$seat_amount"
  upsert_usage_charges "$code"
  set_entitlements "$code" "$max_seats" "$whatsapp" "$all_channels" \
    "$developer_api" "$webhooks"
done

echo "Lago catalog seeded successfully."
