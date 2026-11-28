#!/usr/bin/env bash
# Runs the three acceptance checks against the running service and prints every
# request and response. Needs fresh test data: bash run.sh seed; bash run.sh reset
set -u
BASE=${BASE:-http://127.0.0.1:8080}
TOKEN_A=alpha-test-token-001   # Alpha Fashion, Basic plan (5 receipts per month)
TOKEN_B=beta-test-token-002    # Beta Electronics, Premium plan (20 receipts per month)

status=""; body=""
RESULTS=(); FAILS=0

req() {  # req METHOD PATH TOKEN [JSON]  -> sets $status and $body
    local method=$1 path=$2 token=$3 data=${4:-} out
    echo "\$ curl -X $method $BASE$path -H 'Authorization: Bearer $token'${data:+ -d '$data'}"
    if [ -n "$data" ]; then
        out=$(curl -sS --noproxy '*' -X "$method" "$BASE$path" -H "Authorization: Bearer $token" \
              -H 'Content-Type: application/json' -d "$data" -w $'\n%{http_code}')
    else
        out=$(curl -sS --noproxy '*' -X "$method" "$BASE$path" -H "Authorization: Bearer $token" -w $'\n%{http_code}')
    fi
    status=${out##*$'\n'}; body=${out%$'\n'*}
    echo "$body"; echo "HTTP $status"; echo
}
quiet() {  # same as req but prints one line
    local method=$1 path=$2 token=$3 data=${4:-} out
    out=$(curl -sS --noproxy '*' -X "$method" "$BASE$path" -H "Authorization: Bearer $token" \
          -H 'Content-Type: application/json' -d "$data" -w $'\n%{http_code}')
    status=${out##*$'\n'}; body=${out%$'\n'*}
}
num()  { grep -o "\"$1\": [0-9-]*" <<<"$body" | head -1 | cut -d' ' -f2; }
word() { grep -o "\"$1\": \"[a-z_]*\"" <<<"$body" | head -1 | cut -d'"' -f4; }
rows() { grep -o '"id":' <<<"$body" | wc -l | tr -d ' '; }
check() {  # check "name" expected actual
    if [ "$2" = "$3" ]; then r=PASS; else r=FAIL; FAILS=$((FAILS+1)); fi
    RESULTS+=("$(printf '%-52s expected %-10s actual %-10s %s' "$1" "$2" "$3" "$r")")
}
section() { echo; echo "=================== $1 ==================="; echo; }

section "Setup: who am I?"
req GET /health "$TOKEN_A"
req GET /me "$TOKEN_A"
req GET /me "$TOKEN_B"

section "CHECK 1: normal use (both shops, own data)"
echo "--- Shop A (Alpha Fashion) ---"
req POST /products "$TOKEN_A" '{"sku":"TSHIRT","name":"T-Shirt","price_cents":1500,"discount_percent":10}'
req POST /products "$TOKEN_A" '{"sku":"SOCKS","name":"Socks","price_cents":500}'
req POST /receipts "$TOKEN_A" '{"items":[{"sku":"TSHIRT","qty":2},{"sku":"SOCKS","qty":3}],"extra_discount_percent":5}'
check "1a A creates a receipt (HTTP)" 201 "$status"
check "1a A receipt total in cents (4389 = 43.89)" 4389 "$(num total_cents)"
A_FIRST=$(num id)
req GET "/receipts/$A_FIRST/text" "$TOKEN_A"
echo "--- Shop B (Beta Electronics) ---"
req POST /products "$TOKEN_B" '{"sku":"LAPTOP","name":"Laptop","price_cents":80000,"discount_percent":5}'
req POST /products "$TOKEN_B" '{"sku":"CABLE","name":"USB Cable","price_cents":1000}'
req POST /receipts "$TOKEN_B" '{"items":[{"sku":"LAPTOP","qty":1},{"sku":"CABLE","qty":2}]}'
check "1b B creates a receipt (HTTP)" 201 "$status"
check "1b B receipt total in cents (85800 = 858.00)" 85800 "$(num total_cents)"
B_FIRST=$(num id)
req GET "/receipts/$B_FIRST/text" "$TOKEN_B"

section "CHECK 2: tenant isolation"
req POST /receipts "$TOKEN_B" '{"items":[{"sku":"CABLE","qty":1}]}'
check "2a B creates receipt X (HTTP)" 201 "$status"
X=$(num id)
req GET "/receipts/$X" "$TOKEN_B"
check "2b B reads X (HTTP)" 200 "$status"
B_BEFORE=$body
echo "--- A tries to read B's receipt $X with A's token ---"
req GET "/receipts/$X" "$TOKEN_A"
check "2c A requests X as JSON (HTTP)" 404 "$status"
req GET "/receipts/$X/text" "$TOKEN_A"
check "2d A requests X as text (HTTP)" 404 "$status"
req GET /receipts "$TOKEN_A"
check "2e A's receipt list has only A's 1 receipt" 1 "$(rows)"
echo "--- B reads X again ---"
req GET "/receipts/$X" "$TOKEN_B"
check "2f B reads X again (HTTP)" 200 "$status"
if [ "$body" = "$B_BEFORE" ]; then same=identical; else same=CHANGED; fi
check "2g X is unchanged for B" identical "$same"

section "CHECK 3: plan limit (A: 5 per month, B: 20 per month)"
echo "A already has 1 receipt from check 1. Creating receipts 2 to 5 for A:"
for n in 2 3 4 5; do
    quiet POST /receipts "$TOKEN_A" '{"items":[{"sku":"SOCKS","qty":1}]}'
    echo "  A receipt $n -> HTTP $status"
    check "3a A receipt $n within allowance (HTTP)" 201 "$status"
done
echo
echo "--- A's 6th receipt, over the allowance ---"
req POST /receipts "$TOKEN_A" '{"items":[{"sku":"SOCKS","qty":1}]}'
check "3b A's 6th receipt is refused (HTTP)" 429 "$status"
check "3b error code" plan_limit_reached "$(word error)"
req GET /me "$TOKEN_A"
check "3c A's count stays at 5" 5 "$(num receipts_this_month)"
req GET /receipts "$TOKEN_A"
check "3c A's stored receipts stay at 5" 5 "$(rows)"
echo "B already has 2 receipts. Creating receipts 3 to 6 for B:"
for n in 3 4 5 6; do
    quiet POST /receipts "$TOKEN_B" '{"items":[{"sku":"CABLE","qty":1}]}'
    echo "  B receipt $n -> HTTP $status"
done
echo
check "3d B's 6th receipt succeeds under Premium (HTTP)" 201 "$status"
req GET /me "$TOKEN_B"
check "3d B's count" 6 "$(num receipts_this_month)"

section "SUMMARY (expected vs actual)"
for line in "${RESULTS[@]}"; do echo "$line"; done
echo
if [ "$FAILS" -eq 0 ]; then echo "ALL CHECKS PASSED"; else echo "$FAILS CHECK(S) FAILED"; fi
exit "$FAILS"
