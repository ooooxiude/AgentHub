-- Derived from Stage 08.3 temporary database; reference only, not a migration.
CREATE TABLE agents (
 workspace_id TEXT NOT NULL REFERENCES workspaces(id), id TEXT NOT NULL,
 config TEXT NOT NULL, PRIMARY KEY(workspace_id,id));
CREATE TABLE approvals (
 id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
 task_id TEXT NOT NULL, attempt INTEGER NOT NULL, agent_id TEXT NOT NULL,
 tool_call_id TEXT NOT NULL, tool_name TEXT NOT NULL, arguments TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('pending','approved','denied','expired','consumed','invalidated')),
 created_at REAL NOT NULL, expires_at REAL NOT NULL, decided_at REAL,
 UNIQUE(task_id,attempt,tool_call_id), FOREIGN KEY(task_id,attempt) REFERENCES execution_attempts(task_id,attempt));
CREATE TABLE events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id),
 kind TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE execution_attempts (
 task_id TEXT NOT NULL REFERENCES tasks(id), attempt INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('running','succeeded','failed','interrupted','cancelled')),
 started_at REAL NOT NULL, ended_at REAL, result TEXT,
 PRIMARY KEY(task_id,attempt));
CREATE TABLE messages (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
 sender TEXT, recipient TEXT NOT NULL, request_id TEXT NOT NULL,
 content TEXT NOT NULL, parent_message_id TEXT, created_at REAL NOT NULL,
 UNIQUE(run_id,request_id), UNIQUE(id,run_id),
 FOREIGN KEY(run_id,workspace_id) REFERENCES runs(id,workspace_id),
 FOREIGN KEY(workspace_id,sender) REFERENCES agents(workspace_id,id),
 FOREIGN KEY(workspace_id,recipient) REFERENCES agents(workspace_id,id),
 FOREIGN KEY(parent_message_id,run_id) REFERENCES messages(id,run_id));
CREATE TABLE permission_modes(workspace_id TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('strict','workspace')));
CREATE TABLE policy_decisions(task_id TEXT NOT NULL, attempt INTEGER NOT NULL, tool_call_id TEXT NOT NULL, PRIMARY KEY(task_id,attempt,tool_call_id));
CREATE TABLE run_controls (
 run_id TEXT PRIMARY KEY REFERENCES runs(id), reason TEXT NOT NULL, requested_at REAL NOT NULL);
CREATE TABLE run_history (
 run_id TEXT PRIMARY KEY REFERENCES runs(id), title TEXT, deleted_at REAL);
CREATE TABLE run_test_grants(run_id TEXT PRIMARY KEY REFERENCES runs(id), workspace_id TEXT NOT NULL, approval_id TEXT NOT NULL REFERENCES approvals(id), created_at REAL NOT NULL);
CREATE TABLE runs (
 id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL REFERENCES workspaces(id),
 request_id TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL,
 UNIQUE(workspace_id,request_id), UNIQUE(id,workspace_id));
CREATE TABLE tasks (
 id TEXT PRIMARY KEY, message_id TEXT NOT NULL UNIQUE REFERENCES messages(id),
 status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed','interrupted','cancelled')),
 attempt INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE workspaces (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, directory TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX approvals_run_status ON approvals(run_id,status);
CREATE INDEX events_run_seq ON events(run_id,seq);
CREATE INDEX messages_recipient ON messages(workspace_id,recipient);
CREATE INDEX tasks_status_created ON tasks(status,created_at);
