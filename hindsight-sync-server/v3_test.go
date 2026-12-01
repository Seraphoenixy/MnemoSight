package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestRelayV3SyncConflictsAndBlobs(t *testing.T) {
	s, err := newRelay(t.TempDir(), testToken, defaultMaxRelayBytes)
	if err != nil {
		t.Fatal(err)
	}
	handler := s.handler()

	boot := apiJSON(t, handler, http.MethodPost, v3BootstrapPath, testToken, "dev-a", map[string]any{
		"device_id": "dev-a",
		"items":     []any{},
	})
	if boot.Code != http.StatusOK {
		t.Fatalf("bootstrap failed: %d %s", boot.Code, boot.Body.String())
	}

	blobBytes := []byte("attachment-bytes")
	blobSum := sha256.Sum256(blobBytes)
	blobHex := hex.EncodeToString(blobSum[:])

	// Push referencing missing blob returns 424.
	pushMissing := apiJSON(t, handler, http.MethodPost, v3ChangesPath, testToken, "dev-a", map[string]any{
		"client_batch_id": "batch-1",
		"items": []map[string]any{{
			"client_seq":         1,
			"object_type":        "document",
			"bank_id":            "bank-1",
			"object_id":          "doc-1",
			"op":                 "upsert",
			"local_version":      1,
			"base_relay_version": 0,
			"content_hash":       strings.Repeat("a", 64),
			"payload": map[string]any{
				"blobs": []map[string]any{{"storage_key": "k", "sha256": blobHex, "byte_size": len(blobBytes)}},
			},
		}},
	})
	if pushMissing.Code != http.StatusFailedDependency {
		t.Fatalf("expected 424 when blob missing, got %d", pushMissing.Code)
	}

	// Upload blob then re-submit batch-1.
	putReq := httptest.NewRequest(http.MethodPut, v3BlobsPrefix+blobHex, strings.NewReader(string(blobBytes)))
	putReq.Header.Set("Authorization", "Bearer "+testToken)
	putRec := httptest.NewRecorder()
	handler.ServeHTTP(putRec, putReq)
	if putRec.Code != http.StatusNoContent {
		t.Fatalf("blob upload failed: %d", putRec.Code)
	}

	pushOK := apiJSON(t, handler, http.MethodPost, v3ChangesPath, testToken, "dev-a", map[string]any{
		"client_batch_id": "batch-1",
		"items": []map[string]any{{
			"client_seq":         1,
			"object_type":        "document",
			"bank_id":            "bank-1",
			"object_id":          "doc-1",
			"op":                 "upsert",
			"local_version":      1,
			"base_relay_version": 0,
			"content_hash":       strings.Repeat("a", 64),
			"payload": map[string]any{
				"id":    "doc-1",
				"blobs": []map[string]any{{"storage_key": "k", "sha256": blobHex, "byte_size": len(blobBytes)}},
			},
		}},
	})
	if pushOK.Code != http.StatusOK {
		t.Fatalf("push batch-1 failed: %d %s", pushOK.Code, pushOK.Body.String())
	}

	// Idempotent batch retry does not advance relay_version.
	dup := apiJSON(t, handler, http.MethodPost, v3ChangesPath, testToken, "dev-a", map[string]any{
		"client_batch_id": "batch-1",
		"items":           []map[string]any{},
	})
	var dupBody map[string]any
	_ = json.Unmarshal(dup.Body.Bytes(), &dupBody)
	if dupBody["duplicate_batch"] != true || int(dupBody["last_seq"].(float64)) != 1 {
		t.Fatalf("expected duplicate_batch=true with last_seq=1, got %v", dupBody)
	}

	// Stale base from another device triggers per-object conflict while allowing disjoint objects.
	conflictPush := apiJSON(t, handler, http.MethodPost, v3ChangesPath, testToken, "dev-b", map[string]any{
		"client_batch_id": "batch-b1",
		"items": []map[string]any{
			{
				"client_seq":         1,
				"object_type":        "document",
				"bank_id":            "bank-1",
				"object_id":          "doc-1",
				"op":                 "upsert",
				"local_version":      1,
				"base_relay_version": 0,
				"content_hash":       strings.Repeat("b", 64),
				"payload":            map[string]any{"id": "doc-1"},
			},
			{
				"client_seq":         2,
				"object_type":        "working_rule",
				"bank_id":            "",
				"object_id":          "rule-1",
				"op":                 "upsert",
				"local_version":      1,
				"base_relay_version": 0,
				"content_hash":       strings.Repeat("c", 64),
				"payload":            map[string]any{"id": "rule-1", "content": "Rule B"},
			},
		},
	})
	var cBody map[string]any
	_ = json.Unmarshal(conflictPush.Body.Bytes(), &cBody)
	if len(cBody["accepted"].([]any)) != 1 || len(cBody["conflicts"].([]any)) != 1 {
		t.Fatalf("expected 1 accepted and 1 conflict, got %v", cBody)
	}
}

func TestRelayV3PermanentDeleteRetiresObjectImmediately(t *testing.T) {
	s, err := newRelay(t.TempDir(), testToken, defaultMaxRelayBytes)
	if err != nil {
		t.Fatal(err)
	}
	handler := s.handler()

	boot := apiJSON(t, handler, http.MethodPost, v3BootstrapPath, testToken, "dev-a", map[string]any{
		"device_id": "dev-a",
		"items":     []any{},
	})
	if boot.Code != http.StatusOK {
		t.Fatalf("bootstrap failed: %d %s", boot.Code, boot.Body.String())
	}

	upsert := apiJSON(t, handler, http.MethodPost, v3ChangesPath, testToken, "dev-a", map[string]any{
		"client_batch_id": "create-doc",
		"items": []map[string]any{{
			"client_seq":         1,
			"object_type":        "document",
			"bank_id":            "bank-1",
			"object_id":          "doc-1",
			"op":                 "upsert",
			"local_version":      1,
			"base_relay_version": 0,
			"content_hash":       strings.Repeat("a", 64),
			"payload":            map[string]any{"id": "doc-1"},
		}},
	})
	if upsert.Code != http.StatusOK {
		t.Fatalf("create failed: %d %s", upsert.Code, upsert.Body.String())
	}

	deletion := apiJSON(t, handler, http.MethodPost, v3ChangesPath, testToken, "dev-a", map[string]any{
		"client_batch_id": "delete-doc",
		"items": []map[string]any{{
			"client_seq":         1,
			"object_type":        "document",
			"bank_id":            "bank-1",
			"object_id":          "doc-1",
			"op":                 "delete",
			"local_version":      2,
			"base_relay_version": 1,
			"content_hash":       "deleted",
		}},
	})
	if deletion.Code != http.StatusOK {
		t.Fatalf("delete failed: %d %s", deletion.Code, deletion.Body.String())
	}

	objects, err := s.loadV3ObjectsLocked()
	if err != nil {
		t.Fatal(err)
	}
	if len(objects) != 0 {
		t.Fatalf("deleted object retained as a tombstone: %+v", objects)
	}
	state, err := s.loadV3StateLocked()
	if err != nil {
		t.Fatal(err)
	}
	if state.BaselineProtocol != 2 {
		t.Fatalf("baseline protocol = %d, want 2", state.BaselineProtocol)
	}

	request := httptest.NewRequest(http.MethodGet, v3ChangesPath+"?after_seq=0", nil)
	request.Header.Set("Authorization", "Bearer "+testToken)
	request.Header.Set("X-Hindsight-Baseline-Protocol", "2")
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, request)
	var log struct {
		Changes []v3ChangeLogEntry `json:"changes"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &log); err != nil {
		t.Fatal(err)
	}
	if response.Code != http.StatusOK || len(log.Changes) != 2 || !log.Changes[1].Deleted {
		t.Fatalf("deletion receipt missing: %d %s", response.Code, response.Body.String())
	}

	request = httptest.NewRequest(http.MethodGet, v3BaselinePath, nil)
	request.Header.Set("Authorization", "Bearer "+testToken)
	request.Header.Set("X-Hindsight-Baseline-Protocol", "2")
	response = httptest.NewRecorder()
	handler.ServeHTTP(response, request)
	var baseline struct {
		Items     []v3ObjectRecord `json:"items"`
		Compacted bool             `json:"compacted"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &baseline); err != nil {
		t.Fatal(err)
	}
	if response.Code != http.StatusOK || len(baseline.Items) != 0 || !baseline.Compacted {
		t.Fatalf("authoritative baseline retained deleted object: %d %s", response.Code, response.Body.String())
	}

	stale := apiJSON(t, handler, http.MethodPost, v3ChangesPath, testToken, "dev-a", map[string]any{
		"items": []any{},
	})
	if stale.Code != http.StatusUpgradeRequired {
		t.Fatalf("old client accepted after permanent deletion: %d", stale.Code)
	}

	// An upgraded relay backfills receipts before expiring the original events.
	state.RetiredObjects = nil
	if err := s.saveV3StateLocked(state); err != nil {
		t.Fatal(err)
	}
	if err := s.maintainV3Locked(time.Now().Add(2 * s.historyRetention)); err != nil {
		t.Fatal(err)
	}
	reopened, err := newRelay(s.dir, testToken, defaultMaxRelayBytes)
	if err != nil {
		t.Fatal(err)
	}
	state, err = reopened.loadV3StateLocked()
	if err != nil {
		t.Fatal(err)
	}
	if state.MinSeq != 2 {
		t.Fatalf("history floor = %d, want 2", state.MinSeq)
	}
	push := func(id, op, hash string, baseVersion int64) (result struct {
		Accepted  []v3AcceptedItem `json:"accepted"`
		Conflicts []v3ConflictItem `json:"conflicts"`
	}) {
		t.Helper()
		body, err := json.Marshal(map[string]any{
			"expected_epoch": state.Epoch,
			"items": []v3PushItem{{
				ClientSeq: 1, ObjectType: "document", BankID: "bank-1", ObjectID: id,
				Op: op, LocalVersion: 1, BaseRelayVersion: baseVersion, ContentHash: strings.Repeat(hash, 64),
				Payload: map[string]any{"id": id},
			}},
		})
		if err != nil {
			t.Fatal(err)
		}
		request := httptest.NewRequest(http.MethodPost, v3ChangesPath, bytes.NewReader(body))
		request.Header.Set("Authorization", "Bearer "+testToken)
		request.Header.Set("X-Hindsight-Baseline-Protocol", "2")
		response := httptest.NewRecorder()
		reopened.handler().ServeHTTP(response, request)
		if response.Code != http.StatusOK {
			t.Fatalf("push failed: %d %s", response.Code, response.Body.String())
		}
		if err := json.Unmarshal(response.Body.Bytes(), &result); err != nil {
			t.Fatal(err)
		}
		return result
	}
	if replay := push("doc-1", "upsert", "a", 0); len(replay.Conflicts) != 1 || !replay.Conflicts[0].RelayDeleted || replay.Conflicts[0].RelaySeq != 2 {
		t.Fatalf("lost-ack replay result: %+v", replay)
	}
	if fresh := push("doc-2", "upsert", "b", 0); len(fresh.Accepted) != 1 {
		t.Fatalf("new identity result: %+v", fresh)
	}
	if restore := push("doc-1", "restore", "c", 0); len(restore.Accepted) != 1 || restore.Accepted[0].RelayVersion <= 1 {
		t.Fatalf("explicit restore result: %+v", restore)
	}
	if previousIncarnation := push("doc-1", "upsert", "d", 1); len(previousIncarnation.Conflicts) != 1 {
		t.Fatalf("previous incarnation result: %+v", previousIncarnation)
	}
}
