"""Frank Memory Vault — Phase 1 storage backend.

VaultStore: markdown-first memory storage with YAML frontmatter.
Drop-in replacement for data/memory.json, activated via patch_memory_manager().

Vault layout:
    $FRANK_VAULT_DIR/
        long_term/          permanent
        short_term/         30-day TTL
        cache/              7-day TTL
        handoffs/           session summaries, 90-day TTL (Phase 2)
        working_set.md      pinned active context (Phase 2)
        .trash/<date>/      expired / deleted files — never hard-deleted
        .index-manifest.json  mtime+hash map for lazy Chroma reconcile

Environment:
    FRANK_VAULT_DIR      — vault root (default: $FRANK_IDENTITY_DIR/vault)
    FRANK_VAULT_DISABLED — set "1" to fall through to stock memory.json
"""

import hashlib
import json
import logging
import os
import re
import shutil
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# TTL table
# ---------------------------------------------------------------------------
_TIER_TTL_DAYS: Dict[str, Optional[int]] = {
    "long_term": None,
    "short_term": 30,
    "cache": 7,
    "handoffs": 90,
}

_CONTENT_TIERS = ("long_term", "short_term", "cache")
_ALL_TIERS = ("long_term", "short_term", "cache", "handoffs")

# Fields managed by vault — excluded from generic extra-field passthrough.
_VAULT_FIELDS = frozenset({
    "id", "category", "tier", "source", "owner",
    "created", "updated", "expires", "uses", "text",
})

# Rough character-budget caps for the continuity layer (4 chars ≈ 1 token).
_CHARS_PER_TOKEN = 4
_WORKING_SET_CAP = 800 * _CHARS_PER_TOKEN   # ~3200 chars
_HANDOFF_CAP = 500 * _CHARS_PER_TOKEN       # ~2000 chars


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _slug(text: str, max_words: int = 5) -> str:
    clean = re.sub(r"[^a-z0-9 ]+", "", text.lower())
    words = clean.split()[:max_words]
    return "-".join(words) or "memory"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _default_tier(entry: Dict) -> str:
    src = (entry.get("source") or "").lower()
    if src in ("user", "import"):
        return "long_term"
    return "short_term"


def _expires_iso(tier: str, created_iso: str) -> Optional[str]:
    days = _TIER_TTL_DAYS.get(tier)
    if days is None:
        return None
    try:
        dt = datetime.fromisoformat(created_iso)
    except (ValueError, TypeError):
        dt = datetime.now()
    return (dt + timedelta(days=days)).isoformat(timespec="seconds")


def _coerce_date_str(value: Any) -> Optional[str]:
    """Normalize PyYAML datetime/date objects back to ISO strings."""
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return value
    return None


# ---------------------------------------------------------------------------
# File format
# ---------------------------------------------------------------------------

def _parse_file(path: Path) -> Tuple[Dict, str]:
    """Return (frontmatter_dict, body_text) from a vault .md file."""
    content = path.read_text(encoding="utf-8")
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    try:
        fm: Dict = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError as exc:
        logger.warning("vault: bad frontmatter in %s: %s", path.name, exc)
        return {}, content
    # Normalize date/datetime objects PyYAML may have auto-parsed
    for key in ("created", "updated", "expires"):
        if key in fm:
            fm[key] = _coerce_date_str(fm[key])
    return fm, parts[2].lstrip("\n")


def _build_file(fm: Dict, body: str) -> str:
    """Render YAML frontmatter + body into file content string."""
    header = yaml.safe_dump(
        fm,
        default_flow_style=False,
        allow_unicode=True,
        sort_keys=False,
    )
    return f"---\n{header}---\n{body}\n"


def _fm_from_entry(entry: Dict) -> Tuple[Dict, str]:
    """Convert a MemoryManager-style entry dict → (frontmatter_dict, body_text)."""
    now = _now_iso()
    tier = entry.get("tier") or _default_tier(entry)

    # Derive created from legacy 'timestamp' unix int if no ISO date present
    created = entry.get("created")
    if not created:
        ts = entry.get("timestamp")
        if ts:
            try:
                created = datetime.fromtimestamp(int(ts)).isoformat(timespec="seconds")
            except (ValueError, TypeError, OSError):
                pass
        if not created:
            created = now

    updated = entry.get("updated") or now
    expires_val = entry.get("expires") or _expires_iso(tier, created)

    fm: Dict[str, Any] = {
        "id":       entry.get("id") or str(uuid.uuid4()),
        "category": entry.get("category", "fact"),
        "tier":     tier,
        "source":   entry.get("source", "user"),
        "owner":    entry.get("owner"),
        "created":  created,
        "updated":  updated,
        "expires":  expires_val,
        "uses":     int(entry.get("uses") or 0),
    }

    # Preserve any extra fields (e.g. session_id, timestamp)
    for k, v in entry.items():
        if k not in _VAULT_FIELDS and k not in fm:
            fm[k] = v

    body = entry.get("text", "")
    return fm, body


def _entry_from_fm(fm: Dict, body: str) -> Dict:
    """Convert vault (frontmatter_dict, body) → MemoryManager-style entry dict."""
    entry: Dict[str, Any] = {k: v for k, v in fm.items()}
    entry["text"] = body.strip()

    # Provide backward-compat 'timestamp' (unix int) if callers use it
    if "timestamp" not in entry:
        created_str = fm.get("created")
        if created_str:
            try:
                entry["timestamp"] = int(datetime.fromisoformat(str(created_str)).timestamp())
            except (ValueError, TypeError):
                pass

    return entry


# ---------------------------------------------------------------------------
# VaultStore
# ---------------------------------------------------------------------------

class VaultStore:
    def __init__(self, vault_dir: str):
        self.root = Path(vault_dir)
        self._ensure_dirs()

    # ── Setup ────────────────────────────────────────────────────────────────

    def _ensure_dirs(self):
        for tier in _ALL_TIERS:
            (self.root / tier).mkdir(parents=True, exist_ok=True)

    # ── File helpers ─────────────────────────────────────────────────────────

    def _tier_files(self, tiers=_CONTENT_TIERS) -> List[Path]:
        files: List[Path] = []
        for tier in tiers:
            files.extend((self.root / tier).glob("*.md"))
        return files

    def _make_path(self, entry: Dict, tier: str) -> Path:
        date_str = datetime.now().strftime("%Y-%m-%d")
        slug = _slug(entry.get("text", ""))
        id8 = (entry.get("id") or str(uuid.uuid4()))[:8]
        return self.root / tier / f"{date_str}--{slug}--{id8}.md"

    def _find_file(self, entry_id: str) -> Optional[Path]:
        """Locate the .md file for a given entry id (fast path: match filename suffix)."""
        id8 = entry_id[:8]
        for path in self._tier_files():
            if f"--{id8}" in path.name:
                try:
                    fm, _ = _parse_file(path)
                    if fm.get("id") == entry_id:
                        return path
                except Exception:
                    pass
        return None

    def _write_atomic(self, path: Path, content: str):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(path)

    # ── Public interface (mirrors MemoryManager) ─────────────────────────────

    def load_all(self) -> List[Dict]:
        entries: List[Dict] = []
        for path in self._tier_files():
            try:
                fm, body = _parse_file(path)
                if not fm.get("id"):
                    continue
                entries.append(_entry_from_fm(fm, body))
            except Exception as exc:
                logger.warning("vault: skipping unreadable file %s: %s", path.name, exc)
        return entries

    def save_entry(self, entry: Dict, existing_path: Optional[Path] = None) -> Path:
        """Write or update a single entry. Returns the file path."""
        fm, body = _fm_from_entry(entry)
        fm["updated"] = _now_iso()
        content = _build_file(fm, body)

        if existing_path and existing_path.exists():
            old = existing_path.read_text(encoding="utf-8")
            if old == content:
                return existing_path          # nothing changed
            path = existing_path
        else:
            path = self._make_path(entry, fm["tier"])

        self._write_atomic(path, content)
        return path

    def save_all(self, entries: List[Dict]):
        """Reconcile the full entry list against vault files.

        Entries in vault but absent from the list are moved to .trash.
        New or changed entries are upserted.
        """
        # Index existing files by entry id
        existing: Dict[str, Path] = {}
        for path in self._tier_files():
            try:
                fm, _ = _parse_file(path)
                eid = fm.get("id")
                if eid:
                    existing[eid] = path
            except Exception:
                pass

        incoming_ids = {e["id"] for e in entries if e.get("id")}

        # Trash anything that was removed from the list
        for eid, path in existing.items():
            if eid not in incoming_ids:
                self._move_to_trash(path)

        # Upsert new / changed entries
        for entry in entries:
            eid = entry.get("id")
            if not eid:
                continue
            self.save_entry(entry, existing_path=existing.get(eid))

    def increment_uses(self, ids: List[str]) -> None:
        """Bump the uses counter in individual vault files (no full reload needed)."""
        for entry_id in set(ids):
            path = self._find_file(entry_id)
            if not path:
                continue
            try:
                fm, body = _parse_file(path)
                fm["uses"] = int(fm.get("uses") or 0) + 1
                self._write_atomic(path, _build_file(fm, body))
            except Exception as exc:
                logger.warning("vault: increment_uses failed for %s: %s", entry_id, exc)

    def trash_entry(self, entry_id: str) -> bool:
        """Move a single entry's file to .trash. Returns True if found."""
        path = self._find_file(entry_id)
        if not path:
            return False
        self._move_to_trash(path)
        return True

    def _move_to_trash(self, path: Path):
        date_str = datetime.now().strftime("%Y-%m-%d")
        trash_dir = self.root / ".trash" / date_str
        trash_dir.mkdir(parents=True, exist_ok=True)
        dest = trash_dir / path.name
        if dest.exists():
            dest = trash_dir / f"{path.stem}--{uuid.uuid4().hex[:4]}.md"
        shutil.move(str(path), dest)
        logger.debug("vault: trashed %s", path.name)

    # ── Manifest (lazy Chroma reconcile) ─────────────────────────────────────

    @property
    def _manifest_path(self) -> Path:
        return self.root / ".index-manifest.json"

    def _load_manifest(self) -> Dict[str, str]:
        if not self._manifest_path.exists():
            return {}
        try:
            return json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_manifest(self, manifest: Dict[str, str]):
        content = json.dumps(manifest, indent=2, ensure_ascii=False)
        tmp = self._manifest_path.with_suffix(".tmp")
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(self._manifest_path)

    def _file_key(self, path: Path) -> str:
        stat = path.stat()
        with path.open("rb") as f:
            content_hash = hashlib.md5(f.read()).hexdigest()
        return f"{stat.st_mtime}:{content_hash}"

    def changed_since_manifest(self) -> List[Tuple[Path, str]]:
        """Return (path, entry_id) for files that differ from the stored manifest."""
        manifest = self._load_manifest()
        changed: List[Tuple[Path, str]] = []
        for path in self._tier_files():
            rel = str(path.relative_to(self.root))
            if manifest.get(rel) != self._file_key(path):
                try:
                    fm, _ = _parse_file(path)
                    eid = fm.get("id")
                    if eid:
                        changed.append((path, eid))
                except Exception:
                    pass
        return changed

    def update_manifest(self):
        """Rebuild the manifest from current vault state."""
        manifest = {}
        for path in self._tier_files():
            rel = str(path.relative_to(self.root))
            manifest[rel] = self._file_key(path)
        self._save_manifest(manifest)

    # ── Continuity layer (Phase 2) ───────────────────────────────────────────

    @property
    def _working_set_path(self) -> Path:
        return self.root / "working_set.md"

    def write_working_set(self, text: str) -> Tuple[str, bool]:
        """Overwrite working_set.md. Returns (written_text, was_truncated)."""
        truncated = False
        if len(text) > _WORKING_SET_CAP:
            text = text[:_WORKING_SET_CAP]
            truncated = True
        self._working_set_path.write_text(text, encoding="utf-8")
        return text, truncated

    def write_handoff(self, text: str) -> Path:
        """Write a new handoff file, returning the path."""
        if len(text) > _HANDOFF_CAP:
            text = text[:_HANDOFF_CAP]
        ts = datetime.now().strftime("%Y-%m-%d-%H%M")
        slug = _slug(text)
        path = self.root / "handoffs" / f"{ts}--{slug}.md"
        path.write_text(text, encoding="utf-8")
        return path

    def get_latest_handoff(self) -> Optional[Tuple[str, str]]:
        """Return (timestamp_label, content) of the most recent handoff, or None."""
        handoffs_dir = self.root / "handoffs"
        candidates = sorted(handoffs_dir.glob("*.md"), reverse=True)
        if not candidates:
            return None
        path = candidates[0]
        content = path.read_text(encoding="utf-8").strip()
        m = re.match(r"(\d{4}-\d{2}-\d{2}-\d{4})", path.name)
        ts_label = m.group(1) if m else path.stem
        return ts_label, content

    def build_continuity_block(self) -> str:
        """Assemble the bootstrap block: working set + one most-recent handoff.

        Returns empty string if neither exists.
        Capped at FRANK_BOOTSTRAP_BUDGET tokens (env var, default 1500).
        """
        budget_chars = int(os.environ.get("FRANK_BOOTSTRAP_BUDGET", "1500")) * _CHARS_PER_TOKEN
        parts: List[str] = []

        ws_text = ""
        if self._working_set_path.exists():
            ws_text = self._working_set_path.read_text(encoding="utf-8").strip()
        if ws_text:
            parts.append(f"### Working set (pinned)\n{ws_text}")

        handoff = self.get_latest_handoff()
        if handoff:
            ts_label, hf_text = handoff
            parts.append(f"### Last handoff ({ts_label})\n{hf_text}")

        if not parts:
            return ""

        block = "## Continuity\n" + "\n\n".join(parts)
        if len(block) > budget_chars:
            block = block[:budget_chars] + "\n... [continuity truncated]"
        return block

    # ── TTL sweep (Phase 3) ───────────────────────────────────────────────────

    @property
    def _sweep_marker(self) -> Path:
        return self.root / ".last-sweep"

    def sweep(self, vector=None) -> int:
        """Move files whose `expires` timestamp has passed to .trash/.

        Runs in O(n) over all tier files; fast for small vaults (file stat +
        frontmatter read per file). Chroma entries for swept memories are
        removed when `vector` is provided; otherwise left for manual `rebuild`.

        Returns the count of swept files.
        """
        now = datetime.now()
        swept = 0

        for tier in _ALL_TIERS:
            for path in (self.root / tier).glob("*.md"):
                try:
                    fm, _ = _parse_file(path)
                    expires_str = fm.get("expires")
                    if not expires_str:
                        continue                 # null / permanent
                    expires_dt = datetime.fromisoformat(str(expires_str))
                    if expires_dt >= now:
                        continue
                    entry_id = fm.get("id")
                    self._move_to_trash(path)
                    swept += 1
                    if vector and entry_id:
                        try:
                            vector.remove(entry_id)
                        except Exception:
                            pass
                except Exception as exc:
                    logger.warning("vault sweep: error processing %s: %s", path.name, exc)

        if swept:
            logger.info("vault sweep: expired %d file(s)", swept)
        self._sweep_marker.touch()
        return swept

    def maybe_sweep(self, vector=None) -> bool:
        """Call sweep() if more than 24 hours have passed since last sweep.

        Returns True if a sweep was performed.
        """
        if self._sweep_marker.exists():
            age_secs = datetime.now().timestamp() - self._sweep_marker.stat().st_mtime
            if age_secs < 86_400:
                return False
        self.sweep(vector)
        return True

    # ── Migration ─────────────────────────────────────────────────────────────

    def migrate_from_json(self, json_path: str) -> int:
        """Import all entries from data/memory.json into vault/long_term/.

        Existing entries that already have a vault file are skipped (idempotent).
        After import the source file is copied to <name>.migrated.
        Returns count of newly written files.
        """
        p = Path(json_path)
        if not p.exists():
            logger.warning("vault migrate: source not found: %s", json_path)
            return 0

        try:
            with p.open("r", encoding="utf-8") as f:
                entries: List[Dict] = json.load(f)
        except Exception as exc:
            logger.error("vault migrate: failed to read %s: %s", json_path, exc)
            return 0

        # Pre-index existing vault ids to skip duplicates
        existing_ids = {
            fm["id"]
            for path in self._tier_files()
            for fm, _ in [_parse_file(path)]
            if fm.get("id")
        }

        count = 0
        for raw in entries:
            if not isinstance(raw, dict) or not raw.get("id"):
                continue
            if raw["id"] in existing_ids:
                continue
            entry = dict(raw)
            entry["tier"] = "long_term"
            entry.setdefault("source", "import")
            try:
                self.save_entry(entry)
                count += 1
            except Exception as exc:
                logger.error("vault migrate: entry %s failed: %s", raw.get("id"), exc)

        migrated = p.with_name(p.name + ".migrated")
        if not migrated.exists():
            shutil.copy2(str(p), str(migrated))
            logger.info("vault migrate: source backed up to %s", migrated.name)

        logger.info("vault migrate: %d entries written", count)
        return count


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse
    import sys

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    parser = argparse.ArgumentParser(description="Frank Memory Vault CLI")
    parser.add_argument("--migrate", action="store_true",
                        help="Import data/memory.json into the vault")
    parser.add_argument("--rebuild-manifest", action="store_true",
                        help="Rebuild the .index-manifest.json from current vault state")
    args = parser.parse_args()

    # Resolve vault dir
    vault_dir = os.environ.get("FRANK_VAULT_DIR", "").strip()
    if not vault_dir:
        identity_dir = os.environ.get("FRANK_IDENTITY_DIR", "").strip()
        if not identity_dir or identity_dir.lower() == "none":
            identity_dir = str(Path.home() / "agent-q-memory")
        vault_dir = os.path.join(identity_dir, "vault")

    store = VaultStore(vault_dir)
    print(f"Vault: {vault_dir}")

    if args.migrate:
        # DATA_DIR from constants, fall back to ./data
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
            from src.constants import DATA_DIR
        except Exception:
            DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data")
        json_path = os.path.join(DATA_DIR, "memory.json")
        print(f"Migrating from {json_path} ...")
        n = store.migrate_from_json(json_path)
        print(f"Done — {n} entries imported to {vault_dir}/long_term/")

    if args.rebuild_manifest:
        store.update_manifest()
        print("Manifest rebuilt.")

    if not args.migrate and not args.rebuild_manifest:
        parser.print_help()
