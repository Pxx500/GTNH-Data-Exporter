"""Append-only registry of owned snapshots shared by local MCP processes."""

import json
import os
import sqlite3
import tempfile
import threading
import uuid
from collections import OrderedDict
from contextlib import closing, contextmanager
from pathlib import Path
from weakref import WeakValueDictionary

from .dataset import Dataset, DatasetError, _json
from .flow_index import index_path
from .snapshot_database import verify_copy


# Retain a working set of captures, without limiting registrations or concurrent jobs
_HOT_SNAPSHOTS = 8


class SnapshotRegistry:
    """Own independent indexes while Dataset owns queries and per-snapshot state."""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'registry.sqlite'
        self._datasets = WeakValueDictionary()
        self._recent = OrderedDict()
        self._lock = threading.Lock()
        with self._connect() as connection:
            connection.execute('CREATE TABLE IF NOT EXISTS snapshots ('
                'snapshot_id TEXT PRIMARY KEY, name TEXT NOT NULL, manifest TEXT NOT NULL, '
                'summary TEXT NOT NULL, directory TEXT NOT NULL UNIQUE)')

    @contextmanager
    def _connect(self):
        try:
            with closing(sqlite3.connect(self.path, timeout=30)) as connection:
                connection.row_factory = sqlite3.Row
                with connection:
                    yield connection
        except sqlite3.Error as error:
            raise DatasetError(f'Cannot access snapshot registry: {error}') from error

    def list_snapshots(self):
        with self._connect() as connection:
            snapshots = [json.loads(row[0]) for row in connection.execute(
                'SELECT summary FROM snapshots ORDER BY snapshot_id')]
        return {'snapshots': snapshots, 'total': len(snapshots)}

    def get(self, snapshot_id):
        if not isinstance(snapshot_id, str) or not snapshot_id:
            raise DatasetError('snapshot_id is required. Call list_snapshots to choose a capture')
        with self._lock:
            dataset = self._datasets.get(snapshot_id)
            if dataset is None:
                with self._connect() as connection:
                    row = connection.execute('SELECT directory,manifest FROM snapshots WHERE snapshot_id=?',
                                             (snapshot_id,)).fetchone()
                if row is None:
                    raise DatasetError(f'Unknown snapshot ID: {snapshot_id}. Call list_snapshots')
                dataset = Dataset(self.directory / row['directory'] / 'index.sqlite')
                if dataset.snapshot_id != snapshot_id or not dataset._matches_manifest(row['manifest']):
                    raise DatasetError('Registered snapshot was replaced')
                self._datasets[snapshot_id] = dataset
            self._recent[snapshot_id] = dataset
            self._recent.move_to_end(snapshot_id)
            if len(self._recent) > _HOT_SNAPSHOTS:
                # A trace worker or caller may still own the handle. Never close its jobs.
                _, evicted = self._recent.popitem(last=False)
                evicted._discard_query_cache()
            return dataset

    def compare_snapshots(self, *, snapshot_id, other_snapshot_id, output_id=None, process_ids=None,
                          path_resource_ids=None, limit=10):
        """Follow one output or dependency path across two independently indexed captures."""
        from .snapshot_comparison import compare
        if snapshot_id == other_snapshot_id:
            raise DatasetError('Choose two different snapshot IDs')
        return compare(self.get(snapshot_id), self.get(other_snapshot_id), output_id, process_ids, path_resource_ids, limit)

    def analyze_chain_impact(self, *, snapshot_id, other_snapshot_id, start_id, target_id,
                             path_selection='material', max_depth=64, max_paths=20, limit=5):
        """Check selected dependencies in both directions, including paths unique to the other capture."""
        from .chain_impact import analyze
        if snapshot_id == other_snapshot_id:
            raise DatasetError('Choose two different snapshot IDs')
        return analyze(self.get(snapshot_id), self.get(other_snapshot_id), start_id, target_id, limit,
                       path_selection=path_selection, max_depth=max_depth, max_paths=max_paths)

    @staticmethod
    def _backup(source, destination):
        with closing(sqlite3.connect(f'{source.as_uri()}?mode=ro', uri=True)) as reader:
            with closing(sqlite3.connect(destination)) as writer:
                reader.backup(writer)

    def register_snapshot(self, *, database_path, name):
        """Copy an imported database without rebinding any existing snapshot ID."""
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise DatasetError('name must contain 1 to 200 characters')
        if not isinstance(database_path, str) or not database_path:
            raise DatasetError('database_path must name an imported SQLite index')
        source = Dataset(database_path)
        with self._connect() as connection:
            existing = connection.execute('SELECT manifest,summary FROM snapshots WHERE snapshot_id=?',
                                          (source.snapshot_id,)).fetchone()
        if existing is not None:
            return self._existing(existing, source)
        directory = uuid.uuid4().hex
        destination = self.directory / directory
        try:
            with tempfile.TemporaryDirectory(prefix='.register-', dir=self.directory) as temporary:
                staging = Path(temporary) / 'snapshot'
                staging.mkdir()
                database = staging / 'index.sqlite'
                self._backup(source.path, database)
                copied = Dataset(database)
                if copied._manifest_digest != source._manifest_digest:
                    raise DatasetError('Source snapshot changed during registration. Retry with an immutable index')
                if source.flow_index_status()['status'] == 'ready':
                    self._backup(index_path(source), index_path(copied))
                    if copied.flow_index_status()['status'] != 'ready':
                        raise DatasetError('Prepared flow index changed during registration')
                status = copied.status()
                manifest = status['manifest']
                with copied._connect() as connection:
                    verify_copy(connection, manifest, status['counts'])
                    manifest_json = copied._read_manifest(connection)
                pack = {key: value for key, value in manifest['pack'].items()
                        if value is None or isinstance(value, (str, int, float, bool))}
                mods = manifest['pack'].get('mods', [])
                summary = {'snapshot_id': copied.snapshot_id, 'name': name.strip(),
                           'created_at': manifest['created_at'], 'pack': pack,
                           'mod_count': len(mods),
                           'key_mod_versions': {mod['id']: mod.get('version') for mod in mods
                                                if mod.get('id', '').lower() in ('gregtech', 'dreamcraft', 'notenoughitems')},
                           'counts': status['counts'], 'database_path': str(destination / 'index.sqlite'),
                           'prepared_flow_copied': copied.flow_index_status()['status'] == 'ready'}
                with self._connect() as connection:
                    connection.execute('BEGIN IMMEDIATE')
                    existing = connection.execute('SELECT manifest,summary FROM snapshots WHERE snapshot_id=?',
                                                  (source.snapshot_id,)).fetchone()
                    if existing is not None:
                        return self._existing(existing, source)
                    if destination.exists():
                        raise DatasetError('Snapshot storage destination already exists')
                    connection.execute('INSERT INTO snapshots VALUES(?,?,?,?,?)',
                        (copied.snapshot_id, name.strip(), manifest_json, _json(summary), directory))
                    os.rename(staging, destination)
            return {'snapshot': summary, 'created': True}
        except (OSError, sqlite3.Error) as error:
            raise DatasetError(f'Cannot register snapshot: {error}') from error

    @staticmethod
    def _existing(row, source):
        if not source._matches_manifest(row['manifest']):
            raise DatasetError(f'Snapshot ID {source.snapshot_id} already has different contents. Existing data was preserved')
        return {'snapshot': json.loads(row['summary']), 'created': False}

    def shutdown_trace_searches(self):
        with self._lock:
            datasets = list(self._datasets.values())
        for dataset in datasets:
            dataset.shutdown_trace_searches()
