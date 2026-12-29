# Stage 11A deployed-stack P4 real-model cancel flow for run_host_node_codex_smoke.sh.
# Sourced only when --p4-cancel is used; the default full AC01 flow is unchanged.
# Requires the parent script's helpers/variables (edge_request, task_field,
# compose, pass, fail, dump_host_tail, redact_stream, p4_snapshot_db,
# TASK_ID, STARTUP_CMD_ID, COOKIE, WORK_DIR, P4_CANCEL_KIND, ...).

# Snapshot the host node runner's own SQLite state (read-only): current lease,
# node events and command inbox. This is the authoritative local lease release
# evidence (ControlLeaseReleased + empty current_lease).
p4_snapshot_node_store() {
	local dest="$1"
	python3 - "$WORK_DIR/node.sqlite3" "$dest" <<'PY'
import json
import sqlite3
import sys
import time

source, dest = sys.argv[1:3]
connection = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=5)
connection.row_factory = sqlite3.Row


def rows(query, arguments=()):
    return [dict(row) for row in connection.execute(query, arguments)]


meta = {row["key"]: row["value"] for row in rows("SELECT * FROM node_meta")}
lease = {}
if meta.get("current_lease"):
    try:
        lease = json.loads(meta["current_lease"])
    except json.JSONDecodeError:
        lease = {"raw": meta["current_lease"]}
events = []
for row in rows("SELECT * FROM node_events ORDER BY seq ASC"):
    payload = row.get("payload_json")
    try:
        payload = json.loads(payload)
    except (TypeError, json.JSONDecodeError):
        pass
    events.append(
        {
            "seq": row.get("seq"),
            "eventType": row.get("event_type"),
            "payload": payload,
            "createdAt": row.get("created_at"),
        }
    )
inbox = []
for row in rows("SELECT * FROM node_inbox ORDER BY created_at ASC"):
    receipt = row.get("receipt_json")
    try:
        receipt = json.loads(receipt) if receipt else None
    except json.JSONDecodeError:
        pass
    payload = row.get("payload_json")
    try:
        payload = json.loads(payload) if payload else None
    except json.JSONDecodeError:
        pass
    inbox.append(
        {
            "commandId": row.get("command_id"),
            "status": row.get("status"),
            "payload": payload,
            "receipt": receipt,
            "claimedAt": row.get("created_at"),
            "updatedAt": row.get("updated_at"),
        }
    )
json.dump(
    {
        "capturedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "currentLease": lease,
        "events": events,
        "eventTypes": [event["eventType"] for event in events],
        "inbox": inbox,
    },
    open(dest, "w", encoding="utf-8"),
    indent=2,
    sort_keys=True,
    default=str,
)
PY
}

run_p4_cancel_flow() {
	local evidence="${EVIDENCE_DIR:-$WORK_DIR/evidence/p4-cancel}"
	mkdir -p "$evidence"
	local started_at started_ms
	started_at=$(date -u +%FT%TZ)
	started_ms=$(python3 -c 'import time; print(int(time.time()*1000))')
	echo "==> [p4-cancel] waiting for the real host Codex START_RUN turn to enter PREPARING"
	local deadline=$((SECONDS + WAIT_TIMEOUT))
	local active=0 phase
	while (( SECONDS < deadline )); do
		edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
		[[ "$RESPONSE_STATUS" == "200" ]] ||
			fail "task detail expected 200 while waiting for active turn, got $RESPONSE_STATUS: $RESPONSE_BODY"
		phase=$(task_field phase)
		case "$phase" in
			PREPARING) active=1; break ;;
			WAITING_DECISION|HOLDING|VERIFYING|AWAITING_ACCEPTANCE|DONE|FAILED|BLOCKED|CANCELLED)
				dump_host_tail
				fail "real turn ended before P4 cancel could be posted (phase $phase)" ;;
		esac
		sleep 0.25
	done
	(( active == 1 )) || { dump_host_tail; fail "timed out waiting for PREPARING (phase ${phase:-unknown})"; }
	printf '%s' "$RESPONSE_BODY" > "$evidence/task-active-before-delay.json"
	# Let the real model actually generate for a moment; the prompt is a
	# deliberately long 2500-word no-tools essay, so it is still in flight.
	sleep 1.4
	edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200 at P4 time, got $RESPONSE_STATUS: $RESPONSE_BODY"
	phase=$(task_field phase)
	[[ "$phase" == "PREPARING" ]] || {
		dump_host_tail
		fail "real turn finished before P4 POST (phase $phase) — rerun with a longer prompt"
	}
	printf '%s' "$RESPONSE_BODY" > "$evidence/task-active-at-p4.json"
	local task_rev run_id epoch
	task_rev=$(task_field rev)
	run_id=$(task_field currentRunId)
	epoch=$(task_field currentRunEpoch)
	[[ -n "$task_rev" && -n "$run_id" && -n "$epoch" ]] ||
		fail "task detail missing rev/currentRunId/currentRunEpoch"
	local p4_payload
	p4_payload=$(python3 - "$task_rev" "$run_id" "$epoch" "$P4_CANCEL_KIND" <<'PY'
import json
import sys

rev, run_id, epoch, kind = sys.argv[1:5]
print(
    json.dumps(
        {
            "expectedTaskRev": rev,
            "runId": run_id,
            "epoch": epoch,
            "kind": kind,
            "reason": "Stage 11 deployed-stack P4 real-model cancel E2E",
        },
        separators=(",", ":"),
    )
)
PY
)
	p4_snapshot_db "$evidence/db-active.json"
	p4_snapshot_node_store "$evidence/node-local-active.json"
	echo "==> [p4-cancel] POST P4 $P4_CANCEL_KIND through the Caddy edge (task $TASK_ID run $run_id epoch $epoch rev $task_rev)"
	local p4_at p4_ms
	p4_at=$(date -u +%FT%TZ)
	p4_ms=$(python3 -c 'import time; print(int(time.time()*1000))')
	edge_request -X POST \
		-H 'Content-Type: application/json' \
		-H "Idempotency-Key: stage11-p4-cancel-$(date +%s)" \
		-H "Cookie: $COOKIE" \
		--data-binary "$p4_payload" \
		"https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID/commands"
	printf '%s' "$RESPONSE_BODY" > "$evidence/p4-post-response.json"
	[[ "$RESPONSE_STATUS" == "202" ]] ||
		fail "P4 $P4_CANCEL_KIND expected 202 (queued, not applied), got $RESPONSE_STATUS: $RESPONSE_BODY"
	CANCEL_CMD_ID=$(task_field commandId)
	[[ -n "$CANCEL_CMD_ID" ]] || fail "P4 response missing commandId"
	[[ "$(task_field phase)" == "STOPPING" ]] ||
		fail "P4 response phase expected STOPPING, got $(task_field phase)"
	pass "P4 $P4_CANCEL_KIND accepted through edge: cmd $CANCEL_CMD_ID PENDING, phase STOPPING (202 means queued, not applied)"
	# Capture the STOPPING window while the real turn is being interrupted and
	# the runner has not yet claimed/applied the control command.
	edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200 after P4, got $RESPONSE_STATUS"
	printf '%s' "$RESPONSE_BODY" > "$evidence/task-stopping.json"
	local stopping_phase; stopping_phase=$(task_field phase)
	edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/commands/$CANCEL_CMD_ID"
	if [[ "$RESPONSE_STATUS" == "200" ]]; then
		printf '%s' "$RESPONSE_BODY" > "$evidence/command-cancel-get-at-stopping.json"
	else
		printf '{"note":"user GET command not allowed at stopping","status":%s}\n' "$RESPONSE_STATUS" \
			> "$evidence/command-cancel-get-at-stopping.json"
	fi
	p4_snapshot_db "$evidence/db-stopping.json"
	p4_snapshot_node_store "$evidence/node-local-stopping.json"
	local phases="$stopping_phase" deadline2=$((SECONDS + 90)) saw_cancelled=0
	while (( SECONDS < deadline2 )); do
		edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
		[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200 while waiting CANCELLED, got $RESPONSE_STATUS"
		phase=$(task_field phase)
		case ",$phases," in *",$phase,"*) ;; *) phases="$phases,$phase" ;; esac
		if [[ "$phase" == "CANCELLED" ]]; then saw_cancelled=1; break; fi
		if [[ "$phase" == "FAILED" || "$phase" == "BLOCKED" ]]; then
			dump_host_tail; fail "task entered $phase while waiting for CANCELLED"
		fi
		sleep 0.25
	done
	(( saw_cancelled == 1 )) || { dump_host_tail; fail "timed out waiting for CANCELLED (phases $phases)"; }
	printf '%s' "$RESPONSE_BODY" > "$evidence/task-final.json"
	edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID/events?limit=100"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "task events expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
	printf '%s' "$RESPONSE_BODY" > "$evidence/task-events-final.json"
	edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID/context-manifests?limit=100"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "context manifests expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
	printf '%s' "$RESPONSE_BODY" > "$evidence/context-manifests-final.json"
	p4_snapshot_db "$evidence/db-final.json"
	p4_snapshot_node_store "$evidence/node-local-final.json"
	# Public Caddy/user edge intentionally does not expose Q3 GET /commands/{id}
	# ("API route is not exposed through the public edge", verified 403 in the
	# first attempt). Extract command projections/receipts from the coordinator
	# SQLite snapshot instead; task detail latestControlCommand and task-events
	# also carry the D4 receipt. No secret/auth data is involved.
	python3 - "$evidence/db-final.json" "$evidence/command-startup-final.json" \
		"$evidence/command-cancel-final.json" "$STARTUP_CMD_ID" "$CANCEL_CMD_ID" <<'PY'
import json
import sys


def projection(row):
    receipt = row.get("native_receipt_json")
    if isinstance(receipt, str) and receipt:
        try:
            receipt = json.loads(receipt)
        except json.JSONDecodeError:
            pass
    return {
        "commandId": row.get("command_id"),
        "taskId": row.get("task_id"),
        "runId": row.get("run_id"),
        "epoch": None if row.get("epoch") is None else str(row.get("epoch")),
        "kind": row.get("kind"),
        "status": row.get("status"),
        "nativeReceipt": receipt,
        "claimedBy": row.get("claimed_by"),
        "createdAt": row.get("created_at"),
        "source": "coordinator SQLite commands row (public edge blocks Q3 GET /commands/{id})",
    }


path, startup_out, cancel_out, startup_id, cancel_id = sys.argv[1:6]
data = json.load(open(path, encoding="utf-8"))
rows = {row.get("command_id"): row for row in data.get("commands", [])}
for command_id, out_path in ((startup_id, startup_out), (cancel_id, cancel_out)):
    if command_id not in rows:
        raise SystemExit(f"missing command in db-final: {command_id}")
    json.dump(projection(rows[command_id]), open(out_path, "w", encoding="utf-8"), indent=2, sort_keys=True)
PY
	local finished_at finished_ms
	finished_at=$(date -u +%FT%TZ)
	finished_ms=$(python3 -c 'import time; print(int(time.time()*1000))')
	printf '%s\n' "$phases" > "$evidence/observed-phases.txt"
	compose logs --no-color caddy coordinator web oauth2-proxy host-node-gateway 2>&1 \
		| redact_stream > "$evidence/service-logs-redacted.txt" || true
	if [[ -f "$WORK_DIR/logs/host-node.log" ]]; then
		tail -n 160 "$WORK_DIR/logs/host-node.log" 2>/dev/null \
			| redact_stream > "$evidence/host-node-log-tail-redacted.txt" || true
	fi
	python3 - "$evidence/run-meta.json" "$started_at" "$p4_at" "$finished_at" \
		"$started_ms" "$p4_ms" "$finished_ms" "$phases" "$P4_CANCEL_KIND" \
		"$STARTUP_CMD_ID" "$CANCEL_CMD_ID" "$run_id" "$epoch" "$task_rev" \
		"$TASK_ID" <<'PY'
import json
import sys

(
    out,
    started_at,
    p4_at,
    finished_at,
    started_ms,
    p4_ms,
    finished_ms,
    phases,
    kind,
    startup_cmd,
    cancel_cmd,
    run_id,
    epoch,
    task_rev,
    task_id,
) = sys.argv[1:16]
json.dump(
    {
        "startedAt": started_at,
        "p4PostedAt": p4_at,
        "finishedAt": finished_at,
        "elapsedMs": int(finished_ms) - int(started_ms),
        "p4ToFinishedMs": int(finished_ms) - int(p4_ms),
        "observedPhases": phases.split(","),
        "p4Kind": kind,
        "taskId": task_id,
        "runId": run_id,
        "epoch": epoch,
        "expectedTaskRevAtP4": task_rev,
        "startupCommandId": startup_cmd,
        "cancelCommandId": cancel_cmd,
    },
    open(out, "w", encoding="utf-8"),
    indent=2,
    sort_keys=True,
)
PY
	python3 "$DEPLOY_DIR/tests/smoke/validate_p4_cancel_evidence.py" "$evidence" \
		"$AUTH_FILE" "$WORK_DIR/secrets/node-token" "$WORK_DIR/secrets/n10-token"
	local rc=$?
	(( rc == 0 )) || fail "deployed P4 cancel evidence validation failed (see $evidence)"
	pass "deployed P4 cancel verified: CANCEL_RUN PENDING→APPLIED, START_RUN REJECTED (no false APPLIED), STOPPING→CANCELLED, run CLOSED, lease released, D4 receipt + events/outbox"
	echo "  [p4-cancel] task $TASK_ID run $run_id epoch $epoch startup=$STARTUP_CMD_ID cancel=$CANCEL_CMD_ID"
	echo "  [p4-cancel] phases=$phases elapsed=$((finished_ms - started_ms))ms p4→finished=$((finished_ms - p4_ms))ms"
	echo "  [p4-cancel] raw evidence: $evidence"
}
