package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"maps"
	"os"
	"path/filepath"
)

func (s *relay) v3ObjectsDir() string { return filepath.Join(s.v3Dir(), "objects") }

func v3ObjectDigest(key string) string {
	digest := sha256.Sum256([]byte(key))
	return hex.EncodeToString(digest[:])
}

func (s *relay) v3ObjectPath(key string) string {
	return filepath.Join(s.v3ObjectsDir(), v3ObjectDigest(key)+".json")
}

// The marker makes importing the legacy full snapshot restartable.
func (s *relay) loadV3ObjectsLocked() (map[string]*v3ObjectRecord, error) {
	if s.objectCache != nil {
		return maps.Clone(s.objectCache), nil
	}
	marker := filepath.Join(s.v3Dir(), "objects-v2.ready")
	objects := map[string]*v3ObjectRecord{}
	if _, err := os.Stat(marker); errors.Is(err, os.ErrNotExist) {
		raw, err := os.ReadFile(s.v3ObjectsPath())
		if err != nil && !errors.Is(err, os.ErrNotExist) {
			return nil, err
		}
		if len(raw) > 0 {
			if err := json.Unmarshal(raw, &objects); err != nil {
				return nil, err
			}
		}
		if objects == nil {
			objects = map[string]*v3ObjectRecord{}
		}
		if err := os.MkdirAll(s.v3ObjectsDir(), 0700); err != nil {
			return nil, err
		}
		for key, record := range objects {
			data, err := json.Marshal(record)
			if err != nil {
				return nil, err
			}
			if err := atomicWriteFile(s.v3ObjectsDir(), s.v3ObjectPath(key), data); err != nil {
				return nil, err
			}
		}
		if err := atomicWriteFile(s.v3Dir(), marker, []byte("2\n")); err != nil {
			return nil, err
		}
	} else if err != nil {
		return nil, err
	} else {
		entries, err := os.ReadDir(s.v3ObjectsDir())
		if err != nil {
			return nil, err
		}
		for _, entry := range entries {
			if entry.IsDir() || filepath.Ext(entry.Name()) != ".json" {
				continue
			}
			raw, err := os.ReadFile(filepath.Join(s.v3ObjectsDir(), entry.Name()))
			if err != nil {
				return nil, err
			}
			var record v3ObjectRecord
			if err := json.Unmarshal(raw, &record); err != nil {
				return nil, err
			}
			key := v3ObjectKey(record.ObjectType, record.BankID, record.ObjectID)
			if filepath.Base(s.v3ObjectPath(key)) != entry.Name() {
				return nil, errors.New("invalid v3 object filename")
			}
			objects[key] = &record
		}
	}
	if err := os.Remove(s.v3ObjectsPath()); err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	s.objectCache = objects
	return maps.Clone(objects), nil
}

func (s *relay) saveV3ObjectsLocked(objects map[string]*v3ObjectRecord) error {
	if s.objectCache == nil {
		if _, err := s.loadV3ObjectsLocked(); err != nil {
			return err
		}
	}
	for key, record := range objects {
		if s.objectCache[key] == record {
			continue
		}
		data, err := json.Marshal(record)
		if err != nil {
			return err
		}
		if err := atomicWriteFile(s.v3ObjectsDir(), s.v3ObjectPath(key), data); err != nil {
			return err
		}
	}
	for key := range s.objectCache {
		if _, ok := objects[key]; !ok {
			if err := os.Remove(s.v3ObjectPath(key)); err != nil && !errors.Is(err, os.ErrNotExist) {
				return err
			}
		}
	}
	if err := syncDirectory(s.v3ObjectsDir()); err != nil {
		return err
	}
	s.objectCache = maps.Clone(objects)
	if s.objectCache == nil {
		s.objectCache = map[string]*v3ObjectRecord{}
	}
	return nil
}
