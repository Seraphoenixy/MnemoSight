package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"time"
)

const v3HistoryRetention = 30 * 24 * time.Hour
const v3BlobGrace = 24 * time.Hour
const v3HistoryMaxBytes = 64 * 1024 * 1024

func requireV3BaselineProtocol(w http.ResponseWriter, r *http.Request, st *v3State) bool {
	if st.BaselineProtocol >= 2 && r.Header.Get("X-Hindsight-Baseline-Protocol") != "2" {
		http.Error(w, "Sync client upgrade required: authoritative baseline protocol 2", http.StatusUpgradeRequired)
		return false
	}
	return true
}

type v3LogPosition struct{ Seq, Offset int64 }
type v3Snapshot struct {
	State    v3State
	Items    []*v3ObjectRecord
	Accessed time.Time
}

// The sparse index is rebuilt once after restart/compaction and extended on append.
func (s *relay) v3LogOffsetLocked(after int64) (int64, error) {
	f, err := os.Open(s.v3ChangesPath())
	if err != nil {
		return 0, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return 0, err
	}
	if info.Size() < s.indexedBytes {
		s.logIndex = nil
		s.indexedBytes = 0
		s.indexedRows = 0
	}
	if _, err := f.Seek(s.indexedBytes, io.SeekStart); err != nil {
		return 0, err
	}
	reader := bufio.NewReader(f)
	for {
		line, err := reader.ReadBytes('\n')
		if len(line) > 0 {
			var entry v3ChangeLogEntry
			if err := json.Unmarshal(line, &entry); err != nil {
				return 0, err
			}
			if s.indexedRows%128 == 0 {
				s.logIndex = append(s.logIndex, v3LogPosition{entry.Seq, s.indexedBytes})
			}
			s.indexedBytes += int64(len(line))
			s.indexedRows++
		}
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return 0, err
		}
	}
	index := sort.Search(len(s.logIndex), func(i int) bool { return s.logIndex[i].Seq > after })
	if index > 0 {
		return s.logIndex[index-1].Offset, nil
	}
	return 0, nil
}

func (s *relay) expireV3SnapshotsLocked(now time.Time) {
	for key, snapshot := range s.baselines {
		if now.Sub(snapshot.Accessed) > 5*time.Minute {
			delete(s.baselines, key)
		}
	}
}

func (s *relay) maintainV3Locked(now time.Time) error {
	st, err := s.loadV3StateLocked()
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	objects, err := s.loadV3ObjectsLocked()
	if err != nil {
		return err
	}
	var retained []v3ChangeLogEntry
	var retainedBytes int
	f, err := os.Open(s.v3ChangesPath())
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if err == nil {
		scanner := bufio.NewScanner(f)
		scanner.Buffer(make([]byte, 64*1024), maxV3BodyBytes)
		for scanner.Scan() {
			var entry v3ChangeLogEntry
			if err := json.Unmarshal(scanner.Bytes(), &entry); err != nil {
				f.Close()
				return err
			}
			at, err := time.Parse(time.RFC3339Nano, entry.UpdatedAt)
			// Unknown timestamps are retained until a size limit forces re-baselining.
			if err == nil && now.Sub(at) > s.historyRetention {
				st.MinSeq = max(st.MinSeq, entry.Seq)
				continue
			}
			retained = append(retained, entry)
			retainedBytes += len(scanner.Bytes()) + 1
			for retainedBytes > s.historyMaxBytes && len(retained) > 1 {
				encoded, _ := json.Marshal(retained[0])
				retainedBytes -= len(encoded) + 1
				st.MinSeq = max(st.MinSeq, retained[0].Seq)
				retained = retained[1:]
			}
		}
		scanErr := scanner.Err()
		f.Close()
		if scanErr != nil {
			return scanErr
		}
	}
	removedTombstones := false
	for key, record := range objects {
		if record.Deleted {
			st.RetiredObjects[v3ObjectDigest(key)] = record.Seq
			delete(objects, key)
			removedTombstones = true
		}
	}
	if removedTombstones {
		epoch, err := randomHex(16)
		if err != nil {
			return err
		}
		st.Epoch = epoch
		st.BaselineProtocol = 2
		st.CommittedBatches = map[string]string{}
	}
	journal := v3Commit{State: st, Objects: objects, Changes: retained, ReplaceLog: true}
	data, err := json.Marshal(journal)
	if err != nil {
		return err
	}
	if err := atomicWriteFile(s.v3Dir(), s.v3CommitPath(), data); err != nil {
		return err
	}
	if err := s.finishV3CommitLocked(&journal); err != nil {
		return err
	}
	// Roots include retained historical payloads and in-flight pinned baselines.
	referenced := map[string]bool{}
	mark := func(payload map[string]any) {
		for _, sha := range extractItemBlobHashes(payload) {
			referenced[sha] = true
		}
	}
	for _, record := range objects {
		mark(record.Payload)
	}
	for _, entry := range retained {
		mark(entry.Payload)
	}
	s.expireV3SnapshotsLocked(now)
	for _, snapshot := range s.baselines {
		for _, item := range snapshot.Items {
			mark(item.Payload)
		}
	}
	entries, err := os.ReadDir(s.v3BlobsDir())
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	for _, entry := range entries {
		if entry.IsDir() || !hashPattern.MatchString(entry.Name()) || referenced[entry.Name()] {
			continue
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		if now.Sub(info.ModTime()) < s.blobGrace {
			continue
		}
		if err := os.Remove(filepath.Join(s.v3BlobsDir(), entry.Name())); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
	}
	return syncDirectory(s.v3BlobsDir())
}

func (s *relay) runV3Maintenance(stop <-chan struct{}) {
	run := func() {
		s.v3Mu.Lock()
		defer s.v3Mu.Unlock()
		if err := s.maintainV3Locked(time.Now().UTC()); err != nil {
			log.Printf("sync maintenance: %v", err)
		}
	}
	run()
	ticker := time.NewTicker(time.Hour)
	defer ticker.Stop()
	for {
		select {
		case <-stop:
			return
		case <-ticker.C:
			run()
		}
	}
}

func (s *relay) handleV3Maintenance(w http.ResponseWriter, r *http.Request, principal *authPrincipal) {
	if !principal.IsAdmin {
		http.Error(w, "Admin token required", http.StatusForbidden)
		return
	}
	s.v3Mu.Lock()
	defer s.v3Mu.Unlock()
	if err := s.maintainV3Locked(time.Now().UTC()); err != nil {
		internalError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"completed": true})
}

func (s *relay) handleV3MaintenanceStatus(w http.ResponseWriter, r *http.Request, _ *authPrincipal) {
	s.v3Mu.Lock()
	defer s.v3Mu.Unlock()
	st, err := s.loadV3StateLocked()
	if err != nil {
		internalError(w, err)
		return
	}
	var logBytes int64
	if info, err := os.Stat(s.v3ChangesPath()); err == nil {
		logBytes = info.Size()
	}
	writeJSON(w, http.StatusOK, map[string]any{"min_seq": st.MinSeq, "last_seq": st.LastSeq, "log_bytes": logBytes, "history_max_bytes": s.historyMaxBytes, "history_retention_days": s.historyRetention.Hours() / 24, "blob_grace_hours": s.blobGrace.Hours(), "baseline_protocol": st.BaselineProtocol})
}
