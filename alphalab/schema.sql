PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS research_experiments (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES strategy_projects(id),
    protocol_json TEXT NOT NULL,
    replay_of TEXT REFERENCES research_experiments(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS experiment_candidates (
    experiment_id TEXT NOT NULL REFERENCES research_experiments(id),
    candidate_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    parameters_json TEXT NOT NULL,
    PRIMARY KEY (experiment_id, candidate_id),
    FOREIGN KEY (project_id, revision) REFERENCES strategy_source_packages(project_id, revision)
);

CREATE TABLE IF NOT EXISTS experiment_execution (
    experiment_id TEXT PRIMARY KEY REFERENCES research_experiments(id),
    status TEXT NOT NULL CHECK(status IN ('running', 'cancelling', 'cancelled', 'succeeded', 'failed')),
    selection_json TEXT,
    error TEXT,
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS experiment_trials (
    id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    fold_index INTEGER CHECK(fold_index >= 1),
    stage TEXT NOT NULL CHECK(stage IN ('training', 'validation', 'test'))
        CHECK(stage != 'training' OR fold_index IS NOT NULL),
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK(status IN ('planned', 'queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted')),
    job_id TEXT REFERENCES backtest_jobs(id),
    result_id TEXT REFERENCES backtests(id),
    error TEXT,
    FOREIGN KEY (experiment_id, candidate_id)
        REFERENCES experiment_candidates(experiment_id, candidate_id)
);

CREATE TABLE IF NOT EXISTS strategies (
    id TEXT PRIMARY KEY,
    yaml_path TEXT NOT NULL,
    description TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS backtests (
    id TEXT PRIMARY KEY,
    strategy_id TEXT REFERENCES strategies(id),
    config_yaml TEXT NOT NULL,
    code_version TEXT,
    start_date TEXT,
    end_date TEXT,
    run_at TEXT DEFAULT (datetime('now')),
    total_return REAL,
    annual_return REAL,
    annual_vol REAL,
    sharpe REAL,
    max_drawdown REAL,
    n_periods INTEGER,
    tags TEXT,
    notes TEXT,
    provenance_json TEXT,
    execution_json TEXT,
    event_json TEXT,
    attribution_json TEXT,
    strategy_project_id TEXT,
    strategy_revision INTEGER,
    strategy_source_sha256 TEXT,
    strategy_manifest_json TEXT,
    validation_source TEXT,
    validation_revision INTEGER,
    validation_source_sha256 TEXT,
    validation_output_json TEXT,
    run_diagnostics_json TEXT
);

-- Strategy SDK v1 is the sole current authoring/runtime contract. Existing
-- databases may still contain pre-SDK pipeline tables; StrategyRepository reads
-- those tables once for explicit migration but new databases do not create them.
CREATE TABLE IF NOT EXISTS strategy_projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    profile TEXT NOT NULL DEFAULT 'demo' CHECK(profile IN ('demo', 'runtime')),
    current_revision INTEGER NOT NULL DEFAULT 0,
    draft_parent_revision INTEGER,
    draft_source TEXT NOT NULL,
    draft_source_sha256 TEXT NOT NULL,
    settings_json TEXT NOT NULL DEFAULT '{}',
    built_in INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_strategy_projects_name
    ON strategy_projects(built_in DESC, name);

CREATE TABLE IF NOT EXISTS strategy_source_packages (
    project_id TEXT NOT NULL REFERENCES strategy_projects(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    parent_revision INTEGER,
    source TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    sdk_version INTEGER NOT NULL,
    validator_version TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    parameters_json TEXT NOT NULL,
    data_requirements_json TEXT NOT NULL DEFAULT '{}',
    runtime_requirements_json TEXT NOT NULL DEFAULT '{}',
    environment_json TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY(project_id, revision)
) WITHOUT ROWID;

CREATE UNIQUE INDEX IF NOT EXISTS idx_strategy_source_package_hash
    ON strategy_source_packages(project_id, source_sha256);

-- Strategies share the project's factor library, recipe, and validation source.
-- Package revisions remain project-wide content-addressed snapshots; links retain
-- each strategy's history even when identical strategies share a snapshot.
CREATE TABLE IF NOT EXISTS project_strategies (
    project_id TEXT NOT NULL REFERENCES strategy_projects(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    current_revision INTEGER NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(project_id, id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS project_strategy_packages (
    project_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY(project_id, strategy_id, revision),
    FOREIGN KEY(project_id, strategy_id) REFERENCES project_strategies(project_id, id) ON DELETE CASCADE,
    FOREIGN KEY(project_id, revision) REFERENCES strategy_source_packages(project_id, revision) ON DELETE CASCADE
) WITHOUT ROWID;

-- A strategy module revision points at its frozen strategy.py inside a package.
CREATE TABLE IF NOT EXISTS strategy_module_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    package_revision INTEGER NOT NULL,
    restored_from INTEGER,
    previous_package INTEGER,
    request_id TEXT,
    preview_token TEXT,
    UNIQUE(project_id, strategy_id, request_id),
    FOREIGN KEY(project_id,strategy_id,package_revision)
        REFERENCES project_strategy_packages(project_id,strategy_id,revision) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_strategy_module_revisions_owner
    ON strategy_module_revisions(project_id,strategy_id,id);

-- Project-owned validation.py. The mutable row is the current editor model;
-- packages are immutable run inputs pinned alongside strategy packages.
CREATE TABLE IF NOT EXISTS validation_sources (
    project_id TEXT PRIMARY KEY REFERENCES strategy_projects(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    current_revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS validation_source_packages (
    project_id TEXT NOT NULL REFERENCES strategy_projects(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    source TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    inspection_json TEXT NOT NULL,
    restored_from INTEGER,
    previous_revision INTEGER,
    request_id TEXT,
    preview_token TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY(project_id, revision)
) WITHOUT ROWID;

-- Canonical editable source files. draft_source remains the deterministic
-- assembled runtime artifact for backward compatibility and execution.
CREATE TABLE IF NOT EXISTS strategy_source_units (
    project_id TEXT NOT NULL REFERENCES strategy_projects(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('strategy', 'factor')),
    source TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY(project_id, path)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_strategy_source_units_kind
    ON strategy_source_units(project_id, kind, position);

-- Factor edit revisions reference frozen units in the main strategy package.
-- A NULL package ends a path's lifetime (including renames).
CREATE TABLE IF NOT EXISTS factor_source_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES strategy_projects(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    package_revision INTEGER,
    restored_from INTEGER,
    request_id TEXT,
    preview_token TEXT,
    strategy_id TEXT,
    affected_json TEXT,
    asset_id TEXT REFERENCES factor_assets(id),
    UNIQUE(project_id, request_id)
);
CREATE INDEX IF NOT EXISTS idx_factor_source_revisions_path
    ON factor_source_revisions(project_id, path, id);

-- Stable research identity survives public-ID renames. A NULL current revision
-- retains a deleted lifetime without making its path available to that asset.
CREATE TABLE IF NOT EXISTS factor_assets (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES strategy_projects(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    current_revision_id INTEGER REFERENCES factor_source_revisions(id),
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK(status IN ('candidate', 'observation', 'adopted', 'retired')),
    status_revision INTEGER NOT NULL DEFAULT 1,
    copied_from_asset_id TEXT REFERENCES factor_assets(id),
    copied_from_revision_id INTEGER REFERENCES factor_source_revisions(id),
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_factor_assets_active_path
    ON factor_assets(project_id, path) WHERE current_revision_id IS NOT NULL;
-- Results are stored only after the canonical research evaluator returns. The
-- request and frozen package metadata are kept alongside the complete result.
CREATE TABLE IF NOT EXISTS factor_evidence (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES strategy_projects(id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES factor_assets(id) ON DELETE CASCADE,
    factor_revision_id INTEGER NOT NULL REFERENCES factor_source_revisions(id),
    factor_unit_sha256 TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    package_revision INTEGER NOT NULL,
    package_sha256 TEXT NOT NULL,
    request_json TEXT NOT NULL,
    sample_json TEXT NOT NULL,
    assumptions_json TEXT NOT NULL,
    data_requirements_json TEXT NOT NULL,
    data_manifest_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_factor_evidence_asset
    ON factor_evidence(project_id, asset_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS factor_status_transitions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES strategy_projects(id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES factor_assets(id) ON DELETE CASCADE,
    from_status TEXT NOT NULL,
    to_status TEXT NOT NULL,
    factor_revision_id INTEGER NOT NULL REFERENCES factor_source_revisions(id),
    reason TEXT NOT NULL,
    origin TEXT NOT NULL CHECK(origin IN ('user', 'system_definition_reset')),
    expected_status_revision INTEGER,
    request_id TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_factor_transition_request
    ON factor_status_transitions(asset_id, request_id) WHERE request_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_factor_transition_asset
    ON factor_status_transitions(asset_id, created_at, id);

CREATE TABLE IF NOT EXISTS factor_status_transition_evidence (
    transition_id TEXT NOT NULL REFERENCES factor_status_transitions(id) ON DELETE CASCADE,
    evidence_id TEXT NOT NULL REFERENCES factor_evidence(id),
    PRIMARY KEY (transition_id, evidence_id)
) WITHOUT ROWID;

-- Report publication reservations protect referenced evidence without storing report bodies.
CREATE TABLE IF NOT EXISTS report_reference_reservations (
    id TEXT PRIMARY KEY,
    report_id TEXT NOT NULL,
    request_id TEXT,
    reference_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('reserved', 'confirmed')),
    created_at TEXT DEFAULT (datetime('now')),
    confirmed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_report_reference_reservations_report
    ON report_reference_reservations(report_id, status);

-- Detect edits even if every strategy returns to the same deduplicated package.
CREATE TABLE IF NOT EXISTS project_source_generation (
    project_id TEXT PRIMARY KEY REFERENCES strategy_projects(id) ON DELETE CASCADE,
    generation INTEGER NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS strategy_source_package_units (
    project_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    path TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('strategy', 'factor')),
    source TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(project_id, revision, path),
    FOREIGN KEY(project_id, revision)
        REFERENCES strategy_source_packages(project_id, revision) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS strategy_contract_migrations (
    name TEXT PRIMARY KEY,
    detail_json TEXT NOT NULL DEFAULT '{}',
    migrated_at TEXT DEFAULT (datetime('now'))
);

-- Reusable safe-expression factors. Project revisions copy the complete
-- expression and preprocessing settings so later library edits cannot change
-- historical strategy behavior.
CREATE TABLE IF NOT EXISTS factor_definitions (
    name TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    expression TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'long' CHECK(direction IN ('long', 'short')),
    winsorize REAL NOT NULL DEFAULT 0.01,
    neutralize_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_factor_definitions_updated
    ON factor_definitions(updated_at DESC, name);

CREATE INDEX IF NOT EXISTS idx_backtests_strategy ON backtests(strategy_id);
CREATE INDEX IF NOT EXISTS idx_backtests_run_at ON backtests(run_at DESC);

CREATE TABLE IF NOT EXISTS backtest_jobs (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK(status IN (
        'queued', 'running', 'succeeded', 'failed', 'interrupted'
    )),
    request_json TEXT NOT NULL,
    result_json TEXT,
    result_id TEXT,
    message TEXT,
    error TEXT,
    error_code TEXT,
    error_summary TEXT,
    error_details_json TEXT,
    log_reference TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_backtest_jobs_created
    ON backtest_jobs(created_at DESC);

CREATE TABLE IF NOT EXISTS backtest_returns (
    backtest_id TEXT NOT NULL REFERENCES backtests(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    strategy REAL NOT NULL,
    benchmark REAL,
    PRIMARY KEY (backtest_id, date)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS backtest_weights (
    backtest_id TEXT NOT NULL REFERENCES backtests(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    weight REAL NOT NULL,
    PRIMARY KEY (backtest_id, date, symbol)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS signals (
    id TEXT PRIMARY KEY,
    strategy_id TEXT REFERENCES strategies(id),
    profile TEXT NOT NULL DEFAULT 'demo',
    signal_date TEXT NOT NULL,
    generated_at TEXT DEFAULT (datetime('now')),
    status TEXT DEFAULT 'pending'
);

CREATE INDEX IF NOT EXISTS idx_signals_strategy_latest
    ON signals(strategy_id, signal_date DESC, generated_at DESC);

CREATE TABLE IF NOT EXISTS signal_targets (
    signal_id TEXT NOT NULL REFERENCES signals(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    target_weight REAL NOT NULL,
    current_weight REAL,
    PRIMARY KEY (signal_id, symbol)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    account_id TEXT DEFAULT 'paper',
    signal_id TEXT REFERENCES signals(id),
    symbol TEXT NOT NULL,
    action TEXT NOT NULL,
    quantity REAL NOT NULL,
    price REAL,
    fill_price REAL,
    fill_quantity REAL,
    commission REAL,
    status TEXT DEFAULT 'pending',
    broker_order_id TEXT,
    broker TEXT DEFAULT 'paper',
    submitted_at TEXT DEFAULT (datetime('now')),
    filled_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_orders_signal ON orders(signal_id);
CREATE INDEX IF NOT EXISTS idx_orders_symbol ON orders(symbol);

CREATE TABLE IF NOT EXISTS paper_accounts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    initial_cash REAL NOT NULL,
    cash REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS paper_positions (
    account_id TEXT NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    quantity REAL NOT NULL,
    avg_cost REAL NOT NULL,
    market_price REAL,
    market_value REAL,
    unrealized_pnl REAL,
    price_date TEXT,
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, symbol)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS paper_fills (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES paper_accounts(id),
    order_id TEXT NOT NULL REFERENCES orders(id),
    symbol TEXT NOT NULL,
    action TEXT NOT NULL,
    quantity REAL NOT NULL,
    price REAL NOT NULL,
    commission REAL NOT NULL,
    realized_pnl REAL NOT NULL DEFAULT 0,
    filled_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_paper_fills_account
    ON paper_fills(account_id, filled_at DESC);

CREATE TABLE IF NOT EXISTS paper_allocations (
    account_id TEXT NOT NULL REFERENCES paper_accounts(id),
    sleeve TEXT NOT NULL,
    capital REAL NOT NULL CHECK(capital >= 0),
    PRIMARY KEY (account_id, sleeve)
);

CREATE TABLE IF NOT EXISTS paper_signal_sources (
    signal_id TEXT PRIMARY KEY REFERENCES signals(id),
    strategy_key TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    revision INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_order_details (
    order_id TEXT PRIMARY KEY REFERENCES orders(id),
    sleeve TEXT NOT NULL,
    session TEXT NOT NULL,
    reason TEXT,
    breakdown_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_receipts (
    account_id TEXT NOT NULL REFERENCES paper_accounts(id),
    request_key TEXT NOT NULL,
    intent_hash TEXT NOT NULL,
    report_json TEXT NOT NULL,
    PRIMARY KEY(account_id, request_key)
);

CREATE TABLE IF NOT EXISTS paper_receipt_aliases (
    account_id TEXT NOT NULL,
    request_key TEXT NOT NULL,
    intent_hash TEXT NOT NULL,
    receipt_key TEXT NOT NULL,
    PRIMARY KEY(account_id, request_key),
    FOREIGN KEY(account_id, receipt_key) REFERENCES paper_receipts(account_id, request_key)
);

CREATE TABLE IF NOT EXISTS paper_nav (
    account_id TEXT NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    cash REAL NOT NULL,
    market_value REAL NOT NULL,
    equity REAL NOT NULL,
    PRIMARY KEY (account_id, date)
) WITHOUT ROWID;

-- Risk policy versions. A row is immutable: a new version is inserted instead of
-- updating an existing one, so an old evaluation can always name the rules it used.
CREATE TABLE IF NOT EXISTS risk_policies (
    policy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    scope TEXT NOT NULL,
    scope_id TEXT NOT NULL DEFAULT '',
    limits_json TEXT NOT NULL,
    pause_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (policy_id, version)
) WITHOUT ROWID;

-- Which policy version one account (and optionally one strategy) follows now.
CREATE TABLE IF NOT EXISTS risk_policy_activation (
    account_id TEXT NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    scope_id TEXT NOT NULL DEFAULT '',
    policy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    activated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, scope, scope_id)
) WITHOUT ROWID;

-- The exact account state a check ran against, kept so the check can be replayed.
CREATE TABLE IF NOT EXISTS risk_snapshots (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    taken_at TEXT NOT NULL DEFAULT (datetime('now')),
    price_date TEXT,
    cash REAL NOT NULL,
    equity REAL NOT NULL,
    gross_exposure REAL NOT NULL,
    policy_id TEXT NOT NULL,
    policy_version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    positions_json TEXT NOT NULL,
    prices_json TEXT NOT NULL,
    sha256 TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_risk_snapshots_account
    ON risk_snapshots(account_id, taken_at DESC);

-- Audit record of one risk evaluation: which door, which snapshot, which verdict.
CREATE TABLE IF NOT EXISTS risk_evaluations (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    door TEXT NOT NULL,
    strategy_id TEXT,
    signal_id TEXT,
    preview_id TEXT,
    snapshot_id TEXT NOT NULL,
    policy_id TEXT NOT NULL,
    policy_version INTEGER NOT NULL,
    verdict TEXT NOT NULL,
    findings_json TEXT NOT NULL,
    orders_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_risk_evaluations_account
    ON risk_evaluations(account_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_risk_evaluations_preview
    ON risk_evaluations(preview_id);

-- One row per approved preview that has actually been applied. The insert happens
-- inside the same transaction that writes the fills, so two concurrent requests
-- holding the same approval cannot both execute it: the second insert conflicts
-- and the transaction rolls back untouched. The revision hash is the account state
-- (cash, quantities, average costs, status) the approval was judged against.
CREATE TABLE IF NOT EXISTS risk_preview_claims (
    account_id TEXT NOT NULL,
    preview_id TEXT NOT NULL,
    revision_sha256 TEXT NOT NULL,
    policy_version INTEGER NOT NULL,
    claimed_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, preview_id)
) WITHOUT ROWID;

-- A holdings-risk analysis is reproducible: the frozen inputs are stored next to
-- the result and keyed by their hash, so the same inputs always replay the same
-- numbers, and a missing input is recorded instead of guessed.
CREATE TABLE IF NOT EXISTS risk_analyses (
    input_hash TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    price_date TEXT,
    method TEXT NOT NULL DEFAULT 'holdings_risk_v1',
    inputs_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS research_runs (
    id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    status TEXT NOT NULL,
    request_json TEXT NOT NULL,
    result_json TEXT,
    error TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now')),
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_research_runs_created
    ON research_runs(created_at DESC);

CREATE TABLE IF NOT EXISTS research_artifacts (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    title TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_research_artifacts_updated
    ON research_artifacts(updated_at DESC);

CREATE TABLE IF NOT EXISTS research_run_steps (
    run_id TEXT NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    position INTEGER NOT NULL,
    status TEXT NOT NULL,
    detail_json TEXT,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (run_id, name)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS journal (
    id TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    strategy_id TEXT,
    title TEXT,
    content TEXT NOT NULL,
    tags TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_journal_date ON journal(date DESC);
