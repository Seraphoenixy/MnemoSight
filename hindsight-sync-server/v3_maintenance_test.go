package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestV3MaintenanceBoundsHistoryAndBlobs(t *testing.T) {
	s, err := newRelay(t.TempDir(), testToken, defaultMaxRelayBytes)
	if err != nil {
		t.Fatal(err)
	}
	st, err := s.newV3StateLocked()
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC()
	old := now.Add(-40 * 24 * time.Hour).Format(time.RFC3339Nano)
	digest := sha256.Sum256([]byte("live"))
	live := hex.EncodeToString(digest[:])
	blobs := map[string]string{live: "live", strings.Repeat("a", 64): "orphan", strings.Repeat("b", 64): "upload-in-progress"}
	for sha, data := range blobs {
		path := filepath.Join(s.v3BlobsDir(), sha)
		if err := os.WriteFile(path, []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
		if sha != strings.Repeat("b", 64) {
			os.Chtimes(path, now.Add(-48*time.Hour), now.Add(-48*time.Hour))
		}
	}
	liveRecord := &v3ObjectRecord{ObjectType: "document", BankID: "b", ObjectID: "live", Seq: 2, RelayVersion: 1, UpdatedAt: now.Format(time.RFC3339Nano), Payload: map[string]any{"blobs": []any{map[string]any{"sha256": live}}}}
	gone := &v3ObjectRecord{ObjectType: "document", BankID: "b", ObjectID: "gone", Seq: 1, RelayVersion: 1, Deleted: true, UpdatedAt: old}
	objects := map[string]*v3ObjectRecord{v3ObjectKey("document", "b", "live"): liveRecord, v3ObjectKey("document", "b", "gone"): gone}
	st.LastSeq = 2
	changes := []v3ChangeLogEntry{{Seq: 1, Deleted: true, UpdatedAt: old}, {Seq: 2, UpdatedAt: now.Format(time.RFC3339Nano), Payload: liveRecord.Payload}}
	if err := s.commitV3Locked(st, objects, changes); err != nil {
		t.Fatal(err)
	}
	epoch := st.Epoch
	if err := s.maintainV3Locked(now); err != nil {
		t.Fatal(err)
	}
	state, err := s.loadV3StateLocked()
	if err != nil {
		t.Fatal(err)
	}
	if state.MinSeq != 1 || state.Epoch == epoch || state.BaselineProtocol != 2 {
		t.Fatalf("invalid retention state: %+v", state)
	}
	current, err := s.loadV3ObjectsLocked()
	if err != nil || len(current) != 1 {
		t.Fatalf("tombstone retained: %v %v", current, err)
	}
	if _, err := os.Stat(filepath.Join(s.v3BlobsDir(), strings.Repeat("a", 64))); !os.IsNotExist(err) {
		t.Fatal("orphan retained")
	}
	for _, sha := range []string{live, strings.Repeat("b", 64)} {
		if _, err := os.Stat(filepath.Join(s.v3BlobsDir(), sha)); err != nil {
			t.Fatal(err)
		}
	}
	handler := s.handler()
	stale := apiJSON(t, handler, http.MethodGet, v3ChangesPath+"?after_seq=0", testToken, "", nil)
	var page struct {
		Reset bool `json:"reset_required"`
	}
	json.Unmarshal(stale.Body.Bytes(), &page)
	if !page.Reset {
		t.Fatal("pruned cursor was allowed to resume")
	}
	baseline := apiJSON(t, handler, http.MethodGet, v3BaselinePath, testToken, "", nil)
	if baseline.Code != http.StatusUpgradeRequired {
		t.Fatalf("old baseline client accepted: %d", baseline.Code)
	}
	push := apiJSON(t, handler, http.MethodPost, v3ChangesPath, testToken, "", map[string]any{"items": []any{}})
	if push.Code != http.StatusUpgradeRequired {
		t.Fatalf("old push client accepted: %d", push.Code)
	}
	request := httptest.NewRequest(http.MethodGet, v3BaselinePath, nil)
	request.Header.Set("Authorization", "Bearer "+testToken)
	request.Header.Set("X-Hindsight-Baseline-Protocol", "2")
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, request)
	var modern struct {
		Compacted bool `json:"compacted"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &modern); err != nil || !modern.Compacted {
		t.Fatalf("compaction marker missing: %s", response.Body.String())
	}
	request = httptest.NewRequest(http.MethodPost, v3ChangesPath, strings.NewReader(`{"items":[]}`))
	request.Header.Set("Authorization", "Bearer "+testToken)
	request.Header.Set("X-Hindsight-Baseline-Protocol", "2")
	response = httptest.NewRecorder()
	handler.ServeHTTP(response, request)
	if response.Code != http.StatusConflict {
		t.Fatal("post-compaction push accepted without an epoch")
	}
}

func TestV3MaintenanceRetiresFreshLegacyTombstones(t *testing.T) {
	s, err := newRelay(t.TempDir(), testToken, defaultMaxRelayBytes)
	if err != nil {
		t.Fatal(err)
	}
	st, err := s.newV3StateLocked()
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC()
	key := v3ObjectKey("document", "bank-1", "deleted-now")
	objects := map[string]*v3ObjectRecord{
		key: {
			ObjectType: "document",
			BankID:     "bank-1",
			ObjectID:   "deleted-now",
			Seq:        1,
			Deleted:    true,
			UpdatedAt:  now.Format(time.RFC3339Nano),
		},
	}
	st.LastSeq = 1
	changes := []v3ChangeLogEntry{{
		Seq:        1,
		ObjectType: "document",
		BankID:     "bank-1",
		ObjectID:   "deleted-now",
		Deleted:    true,
		UpdatedAt:  now.Format(time.RFC3339Nano),
	}}
	if err := s.commitV3Locked(st, objects, changes); err != nil {
		t.Fatal(err)
	}
	epoch := st.Epoch
	if err := s.maintainV3Locked(now); err != nil {
		t.Fatal(err)
	}
	state, err := s.loadV3StateLocked()
	if err != nil {
		t.Fatal(err)
	}
	if state.Epoch == epoch || state.BaselineProtocol != 2 {
		t.Fatalf("tombstone retirement did not advance the baseline: %+v", state)
	}
	current, err := s.loadV3ObjectsLocked()
	if err != nil {
		t.Fatal(err)
	}
	if _, retained := current[key]; retained {
		t.Fatal("fresh legacy tombstone retained")
	}
	logged, err := os.ReadFile(s.v3ChangesPath())
	if err != nil || !strings.Contains(string(logged), `"deleted":true`) {
		t.Fatalf("deletion receipt missing: %v %s", err, logged)
	}
}

func TestV3BaselinePinnedAcrossWritesAndIndexedPull(t *testing.T) {
	s, _ := newRelay(t.TempDir(), testToken, defaultMaxRelayBytes)
	st, _ := s.newV3StateLocked()
	first := &v3ObjectRecord{ObjectType: "bank", ObjectID: "one", Seq: 1, RelayVersion: 1}
	second := &v3ObjectRecord{ObjectType: "bank", ObjectID: "two", Seq: 2, RelayVersion: 1}
	objects := map[string]*v3ObjectRecord{v3ObjectKey("bank", "", "one"): first, v3ObjectKey("bank", "", "two"): second}
	var changes []v3ChangeLogEntry
	for i := int64(1); i <= 300; i++ {
		changes = append(changes, v3ChangeLogEntry{Seq: i})
	}
	st.LastSeq = 300
	if err := s.commitV3Locked(st, objects, changes); err != nil {
		t.Fatal(err)
	}
	handler := s.handler()
	page := apiJSON(t, handler, http.MethodGet, v3BaselinePath+"?limit=1", testToken, "", nil)
	var baseline struct {
		Epoch         string `json:"epoch"`
		LastSeq       int64  `json:"last_seq"`
		Authoritative bool   `json:"authoritative"`
	}
	json.Unmarshal(page.Body.Bytes(), &baseline)
	if !baseline.Authoritative {
		t.Fatal("baseline authority missing")
	}
	objects[v3ObjectKey("bank", "", "two")] = &v3ObjectRecord{ObjectType: "bank", ObjectID: "two", Seq: 301, Deleted: true}
	st.LastSeq = 301
	if err := s.commitV3Locked(st, objects, []v3ChangeLogEntry{{Seq: 301}}); err != nil {
		t.Fatal(err)
	}
	next := apiJSON(t, handler, http.MethodGet, v3BaselinePath+"?offset=1&limit=1&epoch="+baseline.Epoch+"&last_seq=300", testToken, "", nil)
	var pinned struct {
		Items []v3ObjectRecord `json:"items"`
	}
	json.Unmarshal(next.Body.Bytes(), &pinned)
	if next.Code != 200 || len(pinned.Items) != 1 || pinned.Items[0].Deleted {
		t.Fatalf("baseline moved: %s", next.Body.String())
	}
	offset, err := s.v3LogOffsetLocked(290)
	if err != nil || offset == 0 {
		t.Fatalf("index not used: %d %v", offset, err)
	}
	pull := apiJSON(t, handler, http.MethodGet, v3ChangesPath+"?after_seq=290", testToken, "", nil)
	var pulled struct {
		Changes []v3ChangeLogEntry `json:"changes"`
	}
	json.Unmarshal(pull.Body.Bytes(), &pulled)
	if len(pulled.Changes) != 11 || pulled.Changes[0].Seq != 291 {
		t.Fatalf("indexed pull skipped entries: %s", pull.Body.String())
	}
}

func TestV3ObjectImportAndDeltaRecovery(t *testing.T) {
	dir := t.TempDir()
	s, _ := newRelay(dir, testToken, defaultMaxRelayBytes)
	st, _ := s.newV3StateLocked()
	record := &v3ObjectRecord{ObjectType: "bank", ObjectID: "legacy", Seq: 1}
	key := v3ObjectKey("bank", "", "legacy")
	raw, _ := json.Marshal(map[string]*v3ObjectRecord{key: record})
	if err := os.WriteFile(s.v3ObjectsPath(), raw, 0600); err != nil {
		t.Fatal(err)
	}
	imported, err := s.loadV3ObjectsLocked()
	if err != nil || len(imported) != 1 {
		t.Fatal(err)
	}
	if _, err := os.Stat(s.v3ObjectsPath()); !os.IsNotExist(err) {
		t.Fatal("legacy snapshot retained")
	}
	added := &v3ObjectRecord{ObjectType: "bank", ObjectID: "new", Seq: 2}
	journal := v3Commit{State: st, Objects: map[string]*v3ObjectRecord{v3ObjectKey("bank", "", "new"): added}, DeltaObjects: true}
	data, _ := json.Marshal(journal)
	if err := atomicWriteFile(s.v3Dir(), s.v3CommitPath(), data); err != nil {
		t.Fatal(err)
	}
	reopened, _ := newRelay(dir, testToken, defaultMaxRelayBytes)
	if _, err := reopened.loadV3StateLocked(); err != nil {
		t.Fatal(err)
	}
	objects, err := reopened.loadV3ObjectsLocked()
	if err != nil || len(objects) != 2 {
		t.Fatalf("delta lost old object: %+v %v", objects, err)
	}
}

func TestV3MaintenanceRequiresAuthentication(t *testing.T) {
	s, _ := newRelay(t.TempDir(), testToken, defaultMaxRelayBytes)
	for _, method := range []string{http.MethodGet, http.MethodPost} {
		request := httptest.NewRequest(method, "/v3/maintenance", nil)
		response := httptest.NewRecorder()
		s.handler().ServeHTTP(response, request)
		if response.Code != http.StatusUnauthorized {
			t.Fatalf("maintenance exposed: %d", response.Code)
		}
	}
}

func TestV3CompactionRecoveryAndSizeWindow(t *testing.T) {
	dir := t.TempDir()
	s, _ := newRelay(dir, testToken, defaultMaxRelayBytes)
	s.historyMaxBytes = 1024
	st, _ := s.newV3StateLocked()
	st.LastSeq = 300
	var changes []v3ChangeLogEntry
	for seq := int64(1); seq <= 300; seq++ {
		changes = append(changes, v3ChangeLogEntry{Seq: seq, UpdatedAt: time.Now().UTC().Format(time.RFC3339Nano)})
	}
	if err := s.commitV3Locked(st, nil, changes); err != nil {
		t.Fatal(err)
	}
	if _, err := s.v3LogOffsetLocked(290); err != nil {
		t.Fatal(err)
	}
	if err := s.maintainV3Locked(time.Now().UTC()); err != nil {
		t.Fatal(err)
	}
	current, _ := s.loadV3StateLocked()
	info, _ := os.Stat(s.v3ChangesPath())
	if current.MinSeq <= 0 || info.Size() > 1024 || current.LastSeq != 300 {
		t.Fatalf("history window not bounded: %+v %d", current, info.Size())
	}
	// Simulate a maintenance crash after publishing intent and before replacing history.
	current.MinSeq = 299
	journal := v3Commit{State: current, ReplaceLog: true, Changes: []v3ChangeLogEntry{{Seq: 300}}}
	raw, _ := json.Marshal(journal)
	if err := atomicWriteFile(s.v3Dir(), s.v3CommitPath(), raw); err != nil {
		t.Fatal(err)
	}
	restarted, _ := newRelay(dir, testToken, defaultMaxRelayBytes)
	recovered, err := restarted.loadV3StateLocked()
	if err != nil || recovered.MinSeq != 299 {
		t.Fatalf("maintenance recovery failed: %+v %v", recovered, err)
	}
	again, err := restarted.loadV3StateLocked()
	if err != nil || again.MinSeq != 299 {
		t.Fatal("recovery was not idempotent")
	}
	pull := apiJSON(t, restarted.handler(), http.MethodGet, v3ChangesPath+"?after_seq=299", testToken, "", nil)
	var page struct {
		Changes []v3ChangeLogEntry `json:"changes"`
	}
	json.Unmarshal(pull.Body.Bytes(), &page)
	if len(page.Changes) != 1 || page.Changes[0].Seq != 300 {
		t.Fatalf("recovered log incorrect: %s", pull.Body.String())
	}
}

func TestV3MaintenancePinsHistoricalBlobAndLeavesUnchangedObjects(t *testing.T) {
	s, _ := newRelay(t.TempDir(), testToken, defaultMaxRelayBytes)
	st, _ := s.newV3StateLocked()
	key := v3ObjectKey("bank", "", "one")
	record := &v3ObjectRecord{ObjectType: "bank", ObjectID: "one", Seq: 1}
	if err := s.commitV3Locked(st, map[string]*v3ObjectRecord{key: record}, nil); err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC()
	old := now.Add(-48 * time.Hour)
	path := s.v3ObjectPath(key)
	if err := os.Chtimes(path, old, old); err != nil {
		t.Fatal(err)
	}
	sha := strings.Repeat("a", 64)
	blob := filepath.Join(s.v3BlobsDir(), sha)
	os.WriteFile(blob, []byte("old baseline attachment"), 0600)
	os.Chtimes(blob, old, old)
	s.baselines = map[string]*v3Snapshot{"pinned": {Accessed: now, Items: []*v3ObjectRecord{{Payload: map[string]any{"blobs": []any{map[string]any{"sha256": sha}}}}}}}
	if err := s.maintainV3Locked(now); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(blob); err != nil {
		t.Fatal("pinned baseline lost its attachment")
	}
	info, _ := os.Stat(path)
	if info.ModTime().UnixMilli() != old.UnixMilli() {
		t.Fatal("unchanged object was rewritten")
	}
	if err := s.maintainV3Locked(now.Add(6 * time.Minute)); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(blob); !os.IsNotExist(err) {
		t.Fatal("expired baseline kept an orphan attachment")
	}
}

func TestV3RetentionFloorNeverRegressesWithInterleavedTimestamps(t *testing.T) {
	s, _ := newRelay(t.TempDir(), testToken, defaultMaxRelayBytes)
	s.historyMaxBytes = 512
	st, _ := s.newV3StateLocked()
	st.LastSeq = 8
	now := time.Now().UTC()
	recent := now.Format(time.RFC3339Nano)
	expired := now.Add(-40 * 24 * time.Hour).Format(time.RFC3339Nano)
	changes := []v3ChangeLogEntry{{Seq: 1, UpdatedAt: recent}, {Seq: 2, UpdatedAt: expired}}
	for seq := int64(3); seq <= 8; seq++ {
		changes = append(changes, v3ChangeLogEntry{Seq: seq, UpdatedAt: recent})
	}
	if err := s.commitV3Locked(st, nil, changes); err != nil {
		t.Fatal(err)
	}
	if err := s.maintainV3Locked(now); err != nil {
		t.Fatal(err)
	}
	current, _ := s.loadV3StateLocked()
	if current.MinSeq < 2 {
		t.Fatalf("retention floor regressed below a removed entry: %d", current.MinSeq)
	}
}
