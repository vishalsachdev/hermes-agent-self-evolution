"""Import session data from Claude-mem database and Claude Code project sessions.

Extends the existing external_importers.py with two additional sources:
1. Claude-mem database (Box backup) — 6,346 structured observations, 13,381 user prompts
2. Claude Code project sessions — full conversation JSONL files at ~/.claude/projects/

These are richer than the built-in ClaudeCodeImporter which only reads history.jsonl (20 entries).
"""

import json
import sqlite3
from pathlib import Path
from typing import Optional


class ClaudeMemImporter:
    """Import structured observations from Claude-mem database.
    
    Claude-mem stores observations from Claude Code sessions in a SQLite database
    with FTS5 full-text search tables. Each observation is an AI-compressed
    representation of a tool execution, with hierarchical structure:
    
    Schema fields (from docs.claude-mem.ai/architecture/database):
    - type: discovery|change|feature|bugfix|decision|refactor
    - title: short summary of what happened
    - subtitle: additional context
    - narrative: natural language description of the observation
    - facts: JSON array of distilled ground-truth facts
    - concepts: JSON array of semantic tags (how-it-works, pattern, problem-solution, gotcha)
    - files_read: JSON array of file paths read
    - files_modified: JSON array of file paths modified
    - discovery_tokens: importance score (higher = more significant)
    - project: which project the session belonged to
    - prompt_number: which prompt in the session triggered this observation
    
    Session summaries have structured fields:
    - request: what the user asked for
    - investigated: what was explored
    - learned: what was discovered
    - completed: what was accomplished
    - next_steps: what remains to do
    - notes: additional context
    
    User prompts are stored raw with FTS5 search.
    
    Data distribution (from DB query):
    - 6,346 observations: discovery(2760), change(1948), feature(932), 
      bugfix(339), decision(249), refactor(118)
    - 2,085 session summaries with full task arcs
    - 13,381 user prompts (Vishal's actual steering language)
    - 6,901 SDK sessions across 15+ projects
    - Date range: 2026-03-01 to 2026-06-19 (3.5 months of sessions)
    
    These are real Claude-Vishal collaborative sessions, not synthetic data.
    This is the richest available source for GEPA evaluation data.
    """

    DEFAULT_DB_PATH = Path.home() / "Library" / "CloudStorage" / "Box-Box" / "backup" / "dotfiles" / "claude-mem" / "claude-mem.db"

    @staticmethod
    def extract_observations(db_path: Optional[Path] = None, limit: int = 0) -> list[dict]:
        """Read structured observations from claude-mem database.
        
        Returns:
            List of dicts with keys: source, task_input, expected_behavior, 
            category, tags, file_paths, session_id, timestamp.
        """
        db = db_path or ClaudeMemImporter.DEFAULT_DB_PATH
        if not db.exists():
            return []

        messages = []
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        try:
            # Get observations with their metadata
            # Schema: id, memory_session_id, project, text, type, title, subtitle,
            #         facts, narrative, concepts, files_read, files_modified,
            #         prompt_number, discovery_tokens, created_at, created_at_epoch
            cursor = conn.execute("""
                SELECT 
                    id,
                    memory_session_id,
                    project,
                    type,
                    title,
                    subtitle,
                    narrative,
                    facts,
                    concepts,
                    files_read,
                    files_modified,
                    discovery_tokens,
                    prompt_number,
                    created_at,
                    created_at_epoch
                FROM observations
                ORDER BY created_at_epoch DESC
                """)
            
            for row in cursor:
                # Parse concepts and files (stored as JSON arrays or pipe-separated)
                try:
                    tags = json.loads(row["concepts"]) if row["concepts"] else []
                except (json.JSONDecodeError, TypeError):
                    tags = []
                
                try:
                    file_paths = json.loads(row["files_read"]) if row["files_read"] else []
                except (json.JSONDecodeError, TypeError):
                    file_paths = []

                # Use title as task_input, subtitle+narrative+facts as expected_behavior
                task_input = row["title"] or ""
                if row["subtitle"]:
                    task_input = f"{task_input}: {row['subtitle']}"
                expected_behavior = row["narrative"] or row["facts"] or ""

                if not task_input or len(task_input) < 5:
                    continue

                # Parse files_modified for file context
                try:
                    files_modified = json.loads(row["files_modified"]) if row["files_modified"] else []
                except (json.JSONDecodeError, TypeError):
                    files_modified = []

                messages.append({
                    "source": "claude-mem",
                    "task_input": task_input,
                    "expected_behavior": expected_behavior,
                    "category": row["type"] or "general",  # discovery, change, feature, bugfix, decision, refactor
                    "tags": tags,  # how-it-works, pattern, problem-solution, gotcha
                    "file_paths": file_paths + files_modified,
                    "project": row["project"] or "",
                    "importance": row["discovery_tokens"] or 0,  # higher = more significant
                    "session_id": row["memory_session_id"] or "",
                    "timestamp": row["created_at_epoch"] or 0,
                })

                if limit and len(messages) >= limit:
                    break

        finally:
            conn.close()

        return messages

    @staticmethod
    def extract_user_prompts(db_path: Optional[Path] = None, limit: int = 0) -> list[dict]:
        """Read user prompts from claude-mem database.
        
        Returns:
            List of dicts with keys: source, task_input, session_id, timestamp.
        """
        db = db_path or ClaudeMemImporter.DEFAULT_DB_PATH
        if not db.exists():
            return []

        messages = []
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.execute("""
                SELECT prompt_text, content_session_id, created_at_epoch
                FROM user_prompts
                WHERE prompt_text IS NOT NULL AND length(prompt_text) > 10
                ORDER BY created_at_epoch DESC
                """)

            for row in cursor:
                messages.append({
                    "source": "claude-mem",
                    "task_input": row["prompt_text"],
                    "session_id": row["content_session_id"] or "",
                    "timestamp": row["created_at_epoch"] or 0,
                })

                if limit and len(messages) >= limit:
                    break

        finally:
            conn.close()

        return messages

    @staticmethod
    def extract_session_summaries(db_path: Optional[Path] = None, limit: int = 0) -> list[dict]:
        """Read session summaries from claude-mem database.
        
        Returns:
            List of dicts with keys: source, task_input, expected_behavior, session_id.
        """
        db = db_path or ClaudeMemImporter.DEFAULT_DB_PATH
        if not db.exists():
            return []

        messages = []
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.execute("""
                SELECT memory_session_id, project, request, investigated, learned, 
                       completed, next_steps, notes, files_read, files_edited,
                       prompt_number, created_at_epoch
                FROM session_summaries
                WHERE request IS NOT NULL AND length(request) > 20
                ORDER BY created_at_epoch DESC
                """)

            for row in cursor:
                # Build expected_behavior from the full task arc
                parts = []
                if row["investigated"]:
                    parts.append(f"Investigated: {row['investigated']}")
                if row["learned"]:
                    parts.append(f"Learned: {row['learned']}")
                if row["completed"]:
                    parts.append(f"Completed: {row['completed']}")
                if row["next_steps"]:
                    parts.append(f"Next steps: {row['next_steps']}")
                if row["notes"]:
                    parts.append(f"Notes: {row['notes']}")
                expected = " | ".join(parts) if parts else row["learned"] or row["request"]

                # Parse files
                try:
                    files_read = json.loads(row["files_read"]) if row["files_read"] else []
                except (json.JSONDecodeError, TypeError):
                    files_read = []
                try:
                    files_edited = json.loads(row["files_edited"]) if row["files_edited"] else []
                except (json.JSONDecodeError, TypeError):
                    files_edited = []

                messages.append({
                    "source": "claude-mem-summary",
                    "task_input": row["request"] or f"Session {row['memory_session_id']}",
                    "expected_behavior": expected,
                    "category": "session-summary",  # full task arc
                    "tags": [],
                    "file_paths": files_read + files_edited,
                    "project": row["project"] or "",
                    "session_id": row["memory_session_id"] or "",
                    "timestamp": row["created_at_epoch"] or 0,
                })

                if limit and len(messages) >= limit:
                    break

        finally:
            conn.close()

        return messages

    @staticmethod
    def extract_all(db_path: Optional[Path] = None, 
                    obs_limit: int = 0, 
                    summary_limit: int = 0,
                    prompt_limit: int = 0,
                    min_importance: int = 0,
                    project_filter: Optional[str] = None) -> list[dict]:
        """Extract all eval examples from claude-mem, combined and optionally filtered.
        
        Args:
            obs_limit: max observations (0 = all)
            summary_limit: max session summaries (0 = all)  
            prompt_limit: max user prompts (0 = all)
            min_importance: filter observations by discovery_tokens threshold
            project_filter: only include observations from this project
            
        Returns:
            Combined list of eval examples from all three sources, sorted by timestamp.
        """
        all_examples = []
        
        # Observations (richest source)
        obs = ClaudeMemImporter.extract_observations(db_path, obs_limit)
        if min_importance > 0:
            obs = [o for o in obs if o.get("importance", 0) >= min_importance]
        if project_filter:
            obs = [o for o in obs if o.get("project", "") == project_filter]
        all_examples.extend(obs)
        
        # Session summaries (full task arcs)
        summaries = ClaudeMemImporter.extract_session_summaries(db_path, summary_limit)
        if project_filter:
            summaries = [s for s in summaries if s.get("project", "") == project_filter]
        all_examples.extend(summaries)
        
        # User prompts (steering language)
        prompts = ClaudeMemImporter.extract_user_prompts(db_path, prompt_limit)
        all_examples.extend(prompts)
        
        # Sort by timestamp descending (most recent first)
        all_examples.sort(key=lambda x: x.get("timestamp", 0), reverse=True)
        
        return all_examples

    @staticmethod
    def get_stats(db_path: Optional[Path] = None) -> dict:
        """Get database statistics for reporting."""
        db = db_path or ClaudeMemImporter.DEFAULT_DB_PATH
        if not db.exists():
            return {"error": "Database not found"}
        
        conn = sqlite3.connect(str(db))
        try:
            stats = {}
            stats["observations"] = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
            stats["session_summaries"] = conn.execute("SELECT COUNT(*) FROM session_summaries").fetchone()[0]
            stats["user_prompts"] = conn.execute("SELECT COUNT(*) FROM user_prompts").fetchone()[0]
            stats["sdk_sessions"] = conn.execute("SELECT COUNT(*) FROM sdk_sessions").fetchone()[0]
            
            # Type distribution
            cursor = conn.execute("SELECT type, COUNT(*) FROM observations GROUP BY type ORDER BY COUNT(*) DESC")
            stats["type_distribution"] = {row[0]: row[1] for row in cursor}
            
            # Project distribution (top 10)
            cursor = conn.execute("SELECT project, COUNT(*) FROM sdk_sessions GROUP BY project ORDER BY COUNT(*) DESC LIMIT 10")
            stats["project_distribution"] = {row[0]: row[1] for row in cursor}
            
            # Date range
            cursor = conn.execute("SELECT MIN(created_at), MAX(created_at) FROM observations")
            row = cursor.fetchone()
            stats["date_range"] = {"start": row[0], "end": row[1]}
            
            return stats
        finally:
            conn.close()


class ClaudeCodeSessionImporter:
    """Import full conversation sessions from Claude Code project files.
    
    Claude Code stores full session transcripts as JSONL at:
        ~/.claude/projects/<project-dir>/<session-uuid>.jsonl
    
    Each line is a JSON object with type, content, role, timestamp, tool calls, etc.
    This is richer than the built-in ClaudeCodeImporter which only reads 
    history.jsonl (user commands only, no assistant responses or tool calls).
    """

    PROJECTS_DIR = Path.home() / ".claude" / "projects"

    @staticmethod
    def extract_messages(limit: int = 0) -> list[dict]:
        """Read user/assistant pairs from Claude Code project session files.
        
        Returns:
            List of dicts with keys: source, task_input, assistant_response, 
            session_id, project, timestamp.
        """
        if not ClaudeCodeSessionImporter.PROJECTS_DIR.exists():
            return []

        messages = []
        session_files = sorted(
            ClaudeCodeSessionImporter.PROJECTS_DIR.rglob("*.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )

        for session_file in session_files:
            project = session_file.parent.name
            session_id = session_file.stem

            current_user_msg = None
            current_assistant_msg = None

            try:
                with open(session_file, encoding="utf-8") as f:
                    for line in f:
                        if not line.strip():
                            continue
                        try:
                            entry = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        entry_type = entry.get("type", "")

                        # User messages
                        if entry_type == "user":
                            content = entry.get("content", "")
                            if isinstance(content, list):
                                # Extract text from content blocks
                                content = " ".join(
                                    block.get("text", "") for block in content
                                    if isinstance(block, dict) and block.get("type") == "text"
                                )
                            if content and len(content) > 10:
                                # Save previous pair
                                if current_user_msg and current_assistant_msg:
                                    messages.append({
                                        "source": "claude-code-session",
                                        "task_input": current_user_msg,
                                        "assistant_response": current_assistant_msg,
                                        "session_id": session_id,
                                        "project": project,
                                    })
                                    if limit and len(messages) >= limit:
                                        return messages

                                current_user_msg = content
                                current_assistant_msg = None

                        # Assistant messages
                        elif entry_type == "assistant":
                            content = entry.get("content", "")
                            if isinstance(content, list):
                                content = " ".join(
                                    block.get("text", "") for block in content
                                    if isinstance(block, dict) and block.get("type") == "text"
                                )
                            if content and current_user_msg:
                                if current_assistant_msg:
                                    current_assistant_msg += "\n" + content
                                else:
                                    current_assistant_msg = content

                # Don't forget the last pair
                if current_user_msg and current_assistant_msg:
                    messages.append({
                        "source": "claude-code-session",
                        "task_input": current_user_msg,
                        "assistant_response": current_assistant_msg,
                        "session_id": session_id,
                        "project": project,
                    })
                    if limit and len(messages) >= limit:
                        return messages

            except Exception:
                continue

        return messages


class CodexSessionImporter:
    """Import session data from Codex CLI.
    
    Codex stores sessions at ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl
    and metadata in ~/.codex/state_5.sqlite (threads table).
    """

    SESSIONS_DIR = Path.home() / ".codex" / "sessions"
    STATE_DB = Path.home() / ".codex" / "state_5.sqlite"

    @staticmethod
    def extract_messages(limit: int = 0) -> list[dict]:
        """Read user/assistant pairs from Codex session files."""
        if not CodexSessionImporter.SESSIONS_DIR.exists():
            return []

        # Get thread metadata for context
        thread_meta = {}
        if CodexSessionImporter.STATE_DB.exists():
            conn = sqlite3.connect(str(CodexSessionImporter.STATE_DB))
            conn.row_factory = sqlite3.Row
            try:
                for row in conn.execute("SELECT id, title, cwd, model, first_user_message FROM threads"):
                    thread_meta[row["id"]] = {
                        "title": row["title"],
                        "cwd": row["cwd"],
                        "model": row["model"],
                        "first_user_message": row["first_user_message"],
                    }
            finally:
                conn.close()

        messages = []
        session_files = sorted(
            CodexSessionImporter.SESSIONS_DIR.rglob("*.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )

        for session_file in session_files:
            # Extract thread ID from filename
            # rollout-2026-06-19T15-09-08-019ee180-6594-7b10-b911-2fc407a2ff58.jsonl
            stem = session_file.stem
            thread_id = stem.split("-")[-1] if "-" in stem else stem
            
            meta = thread_meta.get(thread_id, {})
            project = meta.get("cwd", "")

            current_user_msg = None
            current_assistant_msg = None

            try:
                with open(session_file, encoding="utf-8") as f:
                    for line in f:
                        if not line.strip():
                            continue
                        try:
                            entry = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        entry_type = entry.get("type", "")
                        role = entry.get("role", "")

                        if role == "user" or entry_type == "user":
                            content = entry.get("content", entry.get("message", ""))
                            if isinstance(content, list):
                                content = " ".join(
                                    block.get("text", "") for block in content
                                    if isinstance(block, dict)
                                )
                            if content and len(str(content)) > 10:
                                if current_user_msg and current_assistant_msg:
                                    messages.append({
                                        "source": "codex",
                                        "task_input": current_user_msg,
                                        "assistant_response": current_assistant_msg,
                                        "session_id": thread_id,
                                        "project": project,
                                    })
                                    if limit and len(messages) >= limit:
                                        return messages

                                current_user_msg = str(content)
                                current_assistant_msg = None

                        elif role == "assistant" or entry_type == "assistant":
                            content = entry.get("content", entry.get("message", ""))
                            if isinstance(content, list):
                                content = " ".join(
                                    block.get("text", "") for block in content
                                    if isinstance(block, dict)
                                )
                            if content and current_user_msg:
                                if current_assistant_msg:
                                    current_assistant_msg += "\n" + str(content)
                                else:
                                    current_assistant_msg = str(content)

                if current_user_msg and current_assistant_msg:
                    messages.append({
                        "source": "codex",
                        "task_input": current_user_msg,
                        "assistant_response": current_assistant_msg,
                        "session_id": thread_id,
                        "project": project,
                    })
                    if limit and len(messages) >= limit:
                        return messages

            except Exception:
                continue

        return messages
