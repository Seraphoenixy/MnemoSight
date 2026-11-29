package main

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"
)

const defaultMaxRelayBytes = 512 * 1024 * 1024

type relay struct {
	token            [32]byte
	dir              string
	maxBytes         int64
	v3Mu             sync.Mutex
	logIndex         []v3LogPosition
	indexedBytes     int64
	indexedRows      int64
	baselines        map[string]*v3Snapshot
	objectCache      map[string]*v3ObjectRecord
	historyRetention time.Duration
	historyMaxBytes  int
	blobGrace        time.Duration
	pake             pakeState
}

func newRelay(dir, token string, maxBytes int64) (*relay, error) {
	if len(token) < 32 || strings.ContainsFunc(token, func(r rune) bool { return r < 33 || r > 126 }) {
		return nil, errors.New("HINDSIGHT_SYNC_TOKEN must contain at least 32 printable ASCII characters without spaces")
	}
	if maxBytes <= 0 {
		return nil, errors.New("invalid HINDSIGHT_SYNC_MAX_BYTES")
	}
	if err := os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	return &relay{
		token: sha256.Sum256([]byte("Bearer " + token)), dir: dir, maxBytes: maxBytes,
		historyRetention: v3HistoryRetention, historyMaxBytes: v3HistoryMaxBytes, blobGrace: v3BlobGrace,
	}, nil
}

func (s *relay) handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	})

	mux.HandleFunc("HEAD "+v3StatusPath, s.authenticateV3(s.handleV3Status))
	mux.HandleFunc("GET "+v3StatusPath, s.authenticateV3(s.handleV3Status))
	mux.HandleFunc("POST "+v3BootstrapPath, s.authenticateV3(s.handleV3Bootstrap))
	mux.HandleFunc("POST "+v3ChangesPath, s.authenticateV3(s.handleV3PostChanges))
	mux.HandleFunc("GET "+v3ChangesPath, s.authenticateV3(s.handleV3GetChanges))
	mux.HandleFunc("GET "+v3BaselinePath, s.authenticateV3(s.handleV3Baseline))
	mux.HandleFunc("GET /v3/maintenance", s.authenticateV3(s.handleV3MaintenanceStatus))
	mux.HandleFunc("POST /v3/maintenance", s.authenticateV3(s.handleV3Maintenance))
	mux.HandleFunc("POST "+v3BlobsMissingPath, s.authenticateV3(s.handleV3BlobsMissing))
	mux.HandleFunc(v3BlobsPrefix, s.authenticateV3(s.handleV3Blob))
	mux.HandleFunc("GET "+devicesPath, s.authenticateV3(s.handleDevicesList))
	mux.HandleFunc("POST "+devicesPath, s.authenticateV3(s.handleDevicesRegister))
	mux.HandleFunc("POST "+devicesActionPath, s.authenticateV3(s.handleDeviceAction))
	mux.HandleFunc("GET /v3/auth/config", s.handlePAKEConfig)
	mux.HandleFunc("POST /v3/auth/initialize", s.authenticateV3(s.handlePAKEInitialize))
	mux.HandleFunc("POST /v3/auth/login/challenge", s.handlePAKEChallenge)
	mux.HandleFunc("POST /v3/auth/login/verify", s.handlePAKEVerify)
	return mux
}

func internalError(w http.ResponseWriter, err error) {
	log.Printf("sync storage: %v", err)
	http.Error(w, "Sync storage error", http.StatusInternalServerError)
}

func envOr(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}

func run() error {
	dir := os.Getenv("HINDSIGHT_SYNC_DATA_DIR")
	if dir == "" {
		root := os.Getenv("XDG_DATA_HOME")
		if root == "" {
			home, err := os.UserHomeDir()
			if err != nil {
				return err
			}
			root = filepath.Join(home, ".local", "share")
		}
		dir = filepath.Join(root, "hindsight-sync")
	}
	maxBytes, err := strconv.ParseInt(envOr("HINDSIGHT_SYNC_MAX_BYTES", strconv.Itoa(defaultMaxRelayBytes)), 10, 64)
	if err != nil {
		return errors.New("invalid HINDSIGHT_SYNC_MAX_BYTES")
	}
	s, err := newRelay(dir, os.Getenv("HINDSIGHT_SYNC_TOKEN"), maxBytes)
	if err != nil {
		return err
	}
	for _, setting := range []struct {
		key    string
		unit   time.Duration
		target *time.Duration
	}{
		{"HINDSIGHT_SYNC_HISTORY_RETENTION_DAYS", 24 * time.Hour, &s.historyRetention},
		{"HINDSIGHT_SYNC_BLOB_GRACE_HOURS", time.Hour, &s.blobGrace},
	} {
		if raw := os.Getenv(setting.key); raw != "" {
			value, err := strconv.ParseInt(raw, 10, 32)
			if err != nil || value <= 0 || value > int64((1<<63-1)/setting.unit) {
				return fmt.Errorf("invalid %s", setting.key)
			}
			*setting.target = time.Duration(value) * setting.unit
		}
	}
	if raw := os.Getenv("HINDSIGHT_SYNC_HISTORY_MAX_BYTES"); raw != "" {
		value, err := strconv.Atoi(raw)
		if err != nil || value <= 0 {
			return errors.New("invalid HINDSIGHT_SYNC_HISTORY_MAX_BYTES")
		}
		s.historyMaxBytes = value
	}
	port, err := strconv.Atoi(envOr("HINDSIGHT_SYNC_PORT", "9078"))
	if err != nil || port < 1 || port > 65535 {
		return errors.New("HINDSIGHT_SYNC_PORT must be between 1 and 65535")
	}
	lock, err := lockState(dir)
	if err != nil {
		return fmt.Errorf("lock relay state: %w", err)
	}
	defer lock.Close()
	// Retire legacy tombstones before accepting requests. A delete entry remains
	// in the change log, while authoritative baselines represent absence.
	s.v3Mu.Lock()
	if err := s.maintainV3Locked(time.Now().UTC()); err != nil {
		s.v3Mu.Unlock()
		return fmt.Errorf("initialize relay retention: %w", err)
	}
	s.v3Mu.Unlock()
	stopMaintenance := make(chan struct{})
	maintenanceDone := make(chan struct{})
	defer func() { close(stopMaintenance); <-maintenanceDone }()
	go func() { defer close(maintenanceDone); s.runV3Maintenance(stopMaintenance) }()
	server := &http.Server{
		Addr:              net.JoinHostPort("127.0.0.1", strconv.Itoa(port)),
		Handler:           s.handler(),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Minute,
		WriteTimeout:      15 * time.Minute,
		IdleTimeout:       30 * time.Second,
	}
	log.Printf("Hindsight sync relay listening on %s", server.Addr)
	return server.ListenAndServe()
}

func main() {
	if err := run(); err != nil {
		log.Fatal(err)
	}
}
