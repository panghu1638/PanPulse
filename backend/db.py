"""SQLite 数据库连接 + 建表。复盘记录一张表，按 (symbol, review_date) 唯一。

迁移约定：建表/补列集中在这里。模块级懒建表（IF NOT EXISTS）只作为独立
路径的兜底；补列统一走 ensure_columns，版本推进走 user_version——此后加列
在 MIGRATIONS 里登记版本号，不再在各模块散落 PRAGMA 猜列。
"""
import sqlite3

from config import DB_PATH

# v1 = 基线：现有 CREATE IF NOT EXISTS + 懒建表已把全部表列就位
SCHEMA_VERSION = 1

INTRADAY_ALERT_STATE_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS intraday_alert_state (
    trade_date    TEXT NOT NULL,
    alert_key     TEXT NOT NULL,
    level         TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'pending',
    event_key     TEXT NOT NULL DEFAULT '',
    message       TEXT NOT NULL DEFAULT '',
    attempts      INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT,
    last_error    TEXT NOT NULL DEFAULT '',
    sent_at       TEXT,
    updated_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (trade_date, alert_key)
)
"""

INTRADAY_ALERT_RETRY_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_intraday_alert_retry "
    "ON intraday_alert_state(trade_date, status, next_retry_at)"
)


# 2026-11-20 分时均价偏离回归前向验证：1 分钟线归档（bars=gzip JSON）+ 影子账本
MINUTE_BAR_ARCHIVE_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS minute_bar_archive (
    trade_date  TEXT NOT NULL,
    code        TEXT NOT NULL,
    source      TEXT NOT NULL,
    bar_count   INTEGER NOT NULL,
    bars        BLOB NOT NULL,
    archived_at TEXT NOT NULL,
    PRIMARY KEY (trade_date, code)
)
"""

VWAP_FADE_SIGNALS_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS vwap_fade_signals (
    trade_date   TEXT NOT NULL,
    code         TEXT NOT NULL,
    arm          TEXT NOT NULL,
    bar_time     TEXT NOT NULL,
    signal_price REAL,
    entry_price  REAL,
    close_price  REAL,
    dev_pct      REAL,
    ret_pct      REAL,
    base_pct     REAL,
    excess_pct   REAL,
    tradable     INTEGER NOT NULL,
    in_universe  INTEGER NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (trade_date, code, arm)
)
"""

# 2026-12-20 拍板（财经快讯 Step 1 + P0/P1）：2 表无损 SQLite 存储，两层 AND 转软标签 is_focus
NEWS_ITEMS_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS news_items (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key             TEXT NOT NULL UNIQUE,
    source                TEXT NOT NULL DEFAULT '',
    source_item_id        TEXT NOT NULL DEFAULT '',
    content_hash          TEXT NOT NULL DEFAULT '',
    title                 TEXT NOT NULL,
    detail                TEXT NOT NULL DEFAULT '',
    url                   TEXT NOT NULL DEFAULT '',
    pub_date              TEXT NOT NULL DEFAULT '',
    timestamp             REAL NOT NULL DEFAULT 0,
    first_seen            REAL NOT NULL DEFAULT 0,
    provenance            TEXT NOT NULL DEFAULT '',
    digest_parent         TEXT NOT NULL DEFAULT '',
    category              TEXT NOT NULL DEFAULT '普通快讯',
    is_focus              INTEGER NOT NULL DEFAULT 0,
    direction             TEXT NOT NULL DEFAULT 'neutral',
    matched_entities      TEXT NOT NULL DEFAULT '[]',
    matched_signals       TEXT NOT NULL DEFAULT '[]',
    risk_tags             TEXT NOT NULL DEFAULT '[]',
    stock_hits            TEXT NOT NULL DEFAULT '[]',
    board_hits            TEXT NOT NULL DEFAULT '[]',
    stock_list            TEXT NOT NULL DEFAULT '[]',
    corroborating_sources TEXT NOT NULL DEFAULT '[]',
    filter_version        TEXT NOT NULL DEFAULT '',
    importance_level      INTEGER NOT NULL DEFAULT 0,
    source_tier           TEXT NOT NULL DEFAULT 'T1'
)
"""

NEWS_ITEMS_INDEX_SQLS = (
    "CREATE INDEX IF NOT EXISTS idx_news_items_ts ON news_items(timestamp DESC)",
    "CREATE INDEX IF NOT EXISTS idx_news_items_focus_ts ON news_items(is_focus, timestamp DESC)",
    "CREATE INDEX IF NOT EXISTS idx_news_items_pub_date ON news_items(pub_date)",
    "CREATE INDEX IF NOT EXISTS idx_news_items_src_sid ON news_items(source, source_item_id)",
    "CREATE INDEX IF NOT EXISTS idx_news_items_tier_ts ON news_items(source_tier, timestamp DESC)",
)

NEWS_STOCK_LINKS_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS news_stock_links (
    symbol  TEXT NOT NULL,
    news_id INTEGER NOT NULL,
    ts_code TEXT NOT NULL DEFAULT '',
    name    TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (symbol, news_id)
)
"""

NEWS_STOCK_LINKS_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_news_stock_links_news "
    "ON news_stock_links(news_id)"
)


def ensure_news_tables(conn) -> None:
    """幂等创建财经快讯 2 表及索引（主库初始化与独立测试库共用）。"""
    conn.execute(NEWS_ITEMS_CREATE_SQL)
    ensure_columns(
        conn,
        "news_items",
        {
            "importance_level": "INTEGER NOT NULL DEFAULT 0",
            "source_tier": "TEXT NOT NULL DEFAULT 'T1'",
        },
    )
    for sql in NEWS_ITEMS_INDEX_SQLS:
        conn.execute(sql)
    conn.execute(NEWS_STOCK_LINKS_CREATE_SQL)
    conn.execute(NEWS_STOCK_LINKS_INDEX_SQL)


def ensure_columns(conn, table: str, extra: dict[str, str]) -> None:
    """缺列补 ALTER（同 PRAGMA table_info 猜列语义，单一实现）。"""
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    for name, definition in extra.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    # 2026-12-08 Wave 4：PRAGMA synchronous 是 per-connection 生效，WAL 模式下设 NORMAL
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db():
    conn = get_conn()
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reviews (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol             TEXT NOT NULL,
            name               TEXT DEFAULT '',
            review_date        TEXT NOT NULL,
            trend_summary      TEXT DEFAULT '',
            reason             TEXT DEFAULT '',
            technical_analysis TEXT DEFAULT '',
            market_position    TEXT DEFAULT '',
            risks              TEXT DEFAULT '',
            next_day_plan      TEXT DEFAULT '',
            tags               TEXT DEFAULT '',
            position_status    TEXT DEFAULT 'watch',
            setup_type         TEXT DEFAULT '',
            thesis             TEXT DEFAULT '',
            evidence           TEXT DEFAULT '',
            trigger_price      REAL,
            stop_price         REAL,
            target_price       REAL,
            planned_position   REAL,
            invalidation       TEXT DEFAULT '',
            strong_scenario    TEXT DEFAULT '',
            neutral_scenario   TEXT DEFAULT '',
            weak_scenario      TEXT DEFAULT '',
            confidence         INTEGER,
            execution_score    INTEGER,
            result_r           REAL,
            mistake_tags       TEXT DEFAULT '',
            emotion_cycle      TEXT DEFAULT '',
            volume_environment TEXT DEFAULT '',
            operation_score    INTEGER,
            sector_name        TEXT DEFAULT '',
            sector_stage       TEXT DEFAULT '',
            counter_evidence   TEXT DEFAULT '',
            counter_status     TEXT DEFAULT 'none',
            counter_action     TEXT DEFAULT '',
            strong_index_min   REAL DEFAULT 0.5,
            strong_amount_min  REAL,
            strong_extra_condition TEXT DEFAULT '',
            neutral_index_range REAL DEFAULT 0.5,
            neutral_extra_condition TEXT DEFAULT '',
            weak_index_max     REAL DEFAULT -0.5,
            weak_limit_down_min INTEGER DEFAULT 10,
            weak_extra_condition TEXT DEFAULT '',
            quick_summary      TEXT DEFAULT '',
            next_action        TEXT DEFAULT 'observe',
            trigger_condition  TEXT DEFAULT '',
            execution_plan     TEXT DEFAULT '',
            holding_cost       REAL,
            current_position   REAL,
            position_unit_amount REAL DEFAULT 100000,
            holding_shares     REAL,
            entry_date         TEXT DEFAULT '',
            initial_stop_price REAL,
            max_holding_days   INTEGER DEFAULT 2,
            risk_budget_pct    REAL DEFAULT 0.5,
            logic_status       TEXT DEFAULT 'valid',
            smart_summary      TEXT DEFAULT '',
            smart_risk_score   INTEGER DEFAULT 0,
            exit_date          TEXT DEFAULT '',
            exit_price         REAL,
            exit_reason        TEXT DEFAULT '',
            discipline_violations TEXT DEFAULT '',
            discipline_override_reason TEXT DEFAULT '',
            tomorrow_permission TEXT DEFAULT '',
            tomorrow_action     TEXT DEFAULT '',
            tomorrow_max_position REAL,
            tomorrow_plan_reasons TEXT DEFAULT '',
            plan_triggered      TEXT DEFAULT '',
            execution_status    TEXT DEFAULT '',
            deviation_reason    TEXT DEFAULT '',
            plan_checked_at     TEXT DEFAULT '',
            created_at         TEXT DEFAULT (datetime('now','localtime')),
            updated_at         TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(symbol, review_date)
        )
        """
    )
    columns = {
        "position_status": "TEXT DEFAULT 'watch'",
        "setup_type": "TEXT DEFAULT ''",
        "thesis": "TEXT DEFAULT ''",
        "evidence": "TEXT DEFAULT ''",
        "trigger_price": "REAL",
        "stop_price": "REAL",
        "target_price": "REAL",
        "planned_position": "REAL",
        "invalidation": "TEXT DEFAULT ''",
        "strong_scenario": "TEXT DEFAULT ''",
        "neutral_scenario": "TEXT DEFAULT ''",
        "weak_scenario": "TEXT DEFAULT ''",
        "confidence": "INTEGER",
        "execution_score": "INTEGER",
        "result_r": "REAL",
        "mistake_tags": "TEXT DEFAULT ''",
        "emotion_cycle": "TEXT DEFAULT ''",
        "volume_environment": "TEXT DEFAULT ''",
        "operation_score": "INTEGER",
        "sector_name": "TEXT DEFAULT ''",
        "sector_stage": "TEXT DEFAULT ''",
        "counter_evidence": "TEXT DEFAULT ''",
        "counter_status": "TEXT DEFAULT 'none'",
        "counter_action": "TEXT DEFAULT ''",
        "strong_index_min": "REAL DEFAULT 0.5",
        "strong_amount_min": "REAL",
        "strong_extra_condition": "TEXT DEFAULT ''",
        "neutral_index_range": "REAL DEFAULT 0.5",
        "neutral_extra_condition": "TEXT DEFAULT ''",
        "weak_index_max": "REAL DEFAULT -0.5",
        "weak_limit_down_min": "INTEGER DEFAULT 10",
        "weak_extra_condition": "TEXT DEFAULT ''",
        "quick_summary": "TEXT DEFAULT ''",
        "next_action": "TEXT DEFAULT 'observe'",
        "trigger_condition": "TEXT DEFAULT ''",
        "execution_plan": "TEXT DEFAULT ''",
        "holding_cost": "REAL",
        "current_position": "REAL",
        "position_unit_amount": "REAL DEFAULT 100000",
        "holding_shares": "REAL",
        "entry_date": "TEXT DEFAULT ''",
        "initial_stop_price": "REAL",
        "max_holding_days": "INTEGER DEFAULT 2",
        "risk_budget_pct": "REAL DEFAULT 0.5",
        "logic_status": "TEXT DEFAULT 'valid'",
        "smart_summary": "TEXT DEFAULT ''",
        "smart_risk_score": "INTEGER DEFAULT 0",
        "exit_date": "TEXT DEFAULT ''",
        "exit_price": "REAL",
        "exit_reason": "TEXT DEFAULT ''",
        "discipline_violations": "TEXT DEFAULT ''",
        "discipline_override_reason": "TEXT DEFAULT ''",
        "tomorrow_permission": "TEXT DEFAULT ''",
        "tomorrow_action": "TEXT DEFAULT ''",
        "tomorrow_max_position": "REAL",
        "tomorrow_plan_reasons": "TEXT DEFAULT ''",
        "plan_triggered": "TEXT DEFAULT ''",
        "execution_status": "TEXT DEFAULT ''",
        "deviation_reason": "TEXT DEFAULT ''",
        "plan_checked_at": "TEXT DEFAULT ''",
    }
    existing = {row[1] for row in conn.execute("PRAGMA table_info(reviews)")}
    for name, definition in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE reviews ADD COLUMN {name} {definition}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reviews_symbol ON reviews(symbol)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reviews_date ON reviews(review_date)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS review_versions (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            review_id           INTEGER NOT NULL,
            symbol              TEXT NOT NULL,
            review_date         TEXT NOT NULL,
            version_no          INTEGER NOT NULL,
            reason              TEXT DEFAULT '',
            changed_fields      TEXT DEFAULT '[]',
            snapshot_json       TEXT NOT NULL,
            created_at          TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(review_id, version_no)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_review_versions_review "
        "ON review_versions(review_id, version_no DESC)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS review_pool (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            review_date TEXT NOT NULL,
            symbol      TEXT NOT NULL,
            name        TEXT DEFAULT '',
            priority    TEXT DEFAULT 'normal',
            status      TEXT DEFAULT 'pending',
            sort_order  INTEGER DEFAULT 0,
            stop_order_confirmed INTEGER DEFAULT 0,
            auto_review_status TEXT DEFAULT '',
            auto_data_date TEXT DEFAULT '',
            auto_asset_type TEXT DEFAULT '',
            auto_action TEXT DEFAULT '',
            auto_action_label TEXT DEFAULT '',
            auto_summary TEXT DEFAULT '',
            auto_current_price REAL,
            auto_stop_price REAL,
            auto_stop_basis TEXT DEFAULT '',
            auto_stop_triggered INTEGER DEFAULT 0,
            auto_risk_per_share REAL,
            auto_remaining_risk_yuan REAL,
            auto_risk_budget_yuan REAL,
            auto_max_shares REAL,
            auto_excess_shares REAL,
            auto_target_1r REAL,
            auto_target_2r REAL,
            auto_resistance_price REAL,
            auto_target_basis TEXT DEFAULT '',
            auto_trailing_plan TEXT DEFAULT '',
            auto_sector TEXT DEFAULT '',
            auto_sector_group TEXT DEFAULT '',
            auto_sector_label TEXT DEFAULT '',
            auto_sector_concept TEXT DEFAULT '',
            auto_sector_shell TEXT DEFAULT '',
            auto_market_permission TEXT DEFAULT '',
            auto_market_label TEXT DEFAULT '',
            auto_trigger_condition TEXT DEFAULT '',
            auto_execution_plan TEXT DEFAULT '',
            auto_ma10 REAL,
            auto_ma20 REAL,
            auto_atr14 REAL,
            auto_generated_at TEXT DEFAULT '',
            auto_error TEXT DEFAULT '',
            created_at  TEXT DEFAULT (datetime('now','localtime')),
            updated_at  TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(review_date, symbol)
        )
        """
    )
    pool_columns = {
        "stop_order_confirmed": "INTEGER DEFAULT 0",
        "auto_review_status": "TEXT DEFAULT ''",
        "auto_data_date": "TEXT DEFAULT ''",
        "auto_asset_type": "TEXT DEFAULT ''",
        "auto_action": "TEXT DEFAULT ''",
        "auto_action_label": "TEXT DEFAULT ''",
        "auto_summary": "TEXT DEFAULT ''",
        "auto_current_price": "REAL",
        "auto_stop_price": "REAL",
        "auto_stop_basis": "TEXT DEFAULT ''",
        "auto_stop_triggered": "INTEGER DEFAULT 0",
        "auto_risk_per_share": "REAL",
        "auto_remaining_risk_yuan": "REAL",
        "auto_risk_budget_yuan": "REAL",
        "auto_max_shares": "REAL",
        "auto_excess_shares": "REAL",
        "auto_target_1r": "REAL",
        "auto_target_2r": "REAL",
        "auto_resistance_price": "REAL",
        "auto_target_basis": "TEXT DEFAULT ''",
        "auto_trailing_plan": "TEXT DEFAULT ''",
        "auto_sector": "TEXT DEFAULT ''",
        "auto_sector_group": "TEXT DEFAULT ''",
        "auto_sector_label": "TEXT DEFAULT ''",
        "auto_sector_concept": "TEXT DEFAULT ''",
        "auto_sector_shell": "TEXT DEFAULT ''",
        "auto_market_permission": "TEXT DEFAULT ''",
        "auto_market_label": "TEXT DEFAULT ''",
        "auto_trigger_condition": "TEXT DEFAULT ''",
        "auto_execution_plan": "TEXT DEFAULT ''",
        "auto_ma10": "REAL",
        "auto_ma20": "REAL",
        "auto_atr14": "REAL",
        "auto_generated_at": "TEXT DEFAULT ''",
        "auto_warnings": "TEXT DEFAULT ''",
        "auto_error": "TEXT DEFAULT ''",
    }
    existing_pool = {row[1] for row in conn.execute("PRAGMA table_info(review_pool)")}
    for name, definition in pool_columns.items():
        if name not in existing_pool:
            conn.execute(f"ALTER TABLE review_pool ADD COLUMN {name} {definition}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_review_pool_date ON review_pool(review_date)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS risk_settings (
            id                           INTEGER PRIMARY KEY CHECK (id = 1),
            account_equity_yuan          REAL DEFAULT 0,
            available_cash_yuan          REAL DEFAULT 0,
            daily_pnl_yuan               REAL DEFAULT 0,
            weekly_drawdown_pct          REAL DEFAULT 0,
            daily_loss_limit_pct         REAL DEFAULT 2,
            weekly_drawdown_limit_pct    REAL DEFAULT 5,
            max_portfolio_stop_loss_pct  REAL DEFAULT 2,
            status_date                  TEXT DEFAULT '',
            updated_at                   TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute("INSERT OR IGNORE INTO risk_settings (id) VALUES (1)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS market_phase_history (
            trade_date       TEXT PRIMARY KEY,
            phase            TEXT NOT NULL,
            candidate        INTEGER NOT NULL DEFAULT 0,
            candidate_streak INTEGER NOT NULL DEFAULT 0,
            heat_score       INTEGER NOT NULL DEFAULT 0,
            detail           TEXT DEFAULT '',
            updated_at       TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS theme_events (
            id                       INTEGER PRIMARY KEY AUTOINCREMENT,
            review_date              TEXT NOT NULL,
            title                    TEXT NOT NULL,
            content                  TEXT DEFAULT '',
            source_level             TEXT DEFAULT 'B',
            source_name              TEXT DEFAULT '',
            source_url               TEXT DEFAULT '',
            sector                   TEXT NOT NULL,
            suggested_sectors        TEXT DEFAULT '[]',
            validation_status        TEXT DEFAULT 'unconfirmed',
            validation_summary       TEXT DEFAULT '',
            risk_status              TEXT DEFAULT 'restricted',
            market_permission        TEXT DEFAULT 'observe',
            flow_signal              TEXT DEFAULT 'insufficient',
            flow_signal_label        TEXT DEFAULT '数据不足',
            sector_pct_chg           REAL,
            sector_5d_pct_chg        REAL,
            sector_up_ratio          REAL,
            sector_amount_change_pct REAL,
            etf_net_inflow_5d_yi     REAL,
            created_at               TEXT DEFAULT (datetime('now','localtime')),
            updated_at               TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_memos (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            review_date TEXT NOT NULL UNIQUE,
            content     TEXT DEFAULT '',
            created_at  TEXT DEFAULT (datetime('now','localtime')),
            updated_at  TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_daily_memos_date ON daily_memos(review_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_theme_events_date ON theme_events(review_date)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS screeners (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '',
            hold_days   INTEGER NOT NULL DEFAULT 5,
            target_pct  REAL NOT NULL DEFAULT 5.0,
            benchmark   TEXT DEFAULT '000300.SH',
            color       TEXT DEFAULT '',
            sort_order  INTEGER DEFAULT 0,
            archived    INTEGER DEFAULT 0,
            created_at  TEXT DEFAULT (datetime('now','localtime')),
            updated_at  TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS screener_picks (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            screener_id         INTEGER NOT NULL,
            pick_date           TEXT NOT NULL,
            symbol              TEXT NOT NULL,
            name                TEXT DEFAULT '',
            entry_close         REAL,
            entry_trade_date    TEXT DEFAULT '',
            note                TEXT DEFAULT '',
            sector              TEXT DEFAULT '',
            risk_level          TEXT DEFAULT '',
            day_returns         TEXT DEFAULT '',
            max_return_pct      REAL,
            end_return_pct      REAL,
            next_day_return_pct REAL,
            day_excess          TEXT DEFAULT '',
            max_excess_pct      REAL,
            end_excess_pct      REAL,
            next_day_excess_pct REAL,
            settled             INTEGER DEFAULT 0,
            evaluated_at        TEXT DEFAULT '',
            created_at          TEXT DEFAULT (datetime('now','localtime')),
            updated_at          TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(screener_id, pick_date, symbol)
        )
        """
    )
    screener_columns = {
        "description": "TEXT DEFAULT ''",
        "target_pct": "REAL NOT NULL DEFAULT 5.0",
        "benchmark": "TEXT DEFAULT '000300.SH'",
        "color": "TEXT DEFAULT ''",
        "sort_order": "INTEGER DEFAULT 0",
        "archived": "INTEGER DEFAULT 0",
    }
    pick_columns = {
        "entry_close": "REAL",
        "entry_trade_date": "TEXT DEFAULT ''",
        "note": "TEXT DEFAULT ''",
        "sector": "TEXT DEFAULT ''",
        "risk_level": "TEXT DEFAULT ''",
        "day_returns": "TEXT DEFAULT ''",
        "max_return_pct": "REAL",
        "end_return_pct": "REAL",
        "next_day_return_pct": "REAL",
        "day_excess": "TEXT DEFAULT ''",
        "max_excess_pct": "REAL",
        "end_excess_pct": "REAL",
        "next_day_excess_pct": "REAL",
        "settled": "INTEGER DEFAULT 0",
        "evaluated_at": "TEXT DEFAULT ''",
        # 2026-08-31：T+1 纯一字（open==high==low）实际买不进，结算标记不计战绩
        "unbuyable": "INTEGER DEFAULT 0",
    }
    if "screeners" in {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
        existing_screener = {row[1] for row in conn.execute("PRAGMA table_info(screeners)")}
        for name, definition in screener_columns.items():
            if name not in existing_screener:
                conn.execute(f"ALTER TABLE screeners ADD COLUMN {name} {definition}")
        existing_pick = {row[1] for row in conn.execute("PRAGMA table_info(screener_picks)")}
        for name, definition in pick_columns.items():
            if name not in existing_pick:
                conn.execute(f"ALTER TABLE screener_picks ADD COLUMN {name} {definition}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_screeners_archived ON screeners(archived, sort_order, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_screener_picks_date ON screener_picks(screener_id, pick_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_screener_picks_symbol ON screener_picks(screener_id, symbol)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS radar_signals (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_code             TEXT NOT NULL,
            signal_type         TEXT DEFAULT 'etf_repair',
            instrument_type     TEXT DEFAULT 'etf',
            board_code          TEXT DEFAULT '',
            name                TEXT DEFAULT '',
            sector              TEXT DEFAULT '',
            role                TEXT DEFAULT '',
            signal_date         TEXT NOT NULL,
            stage               TEXT DEFAULT '',
            score               REAL,
            confidence          REAL,
            coverage            REAL,
            evidence            TEXT DEFAULT '',
            invalidation        TEXT DEFAULT '',
            snapshot_at         TEXT DEFAULT '',
            trigger_close       REAL,
            sector_relative_pct REAL,
            flow_3d_yi          REAL,
            large_order_net_yi  REAL,
            sector_up_ratio     REAL,
            day_returns         TEXT DEFAULT '',
            max_return_pct      REAL,
            end_return_pct      REAL,
            next_day_return_pct REAL,
            day_excess          TEXT DEFAULT '',
            max_excess_pct      REAL,
            end_excess_pct      REAL,
            next_day_excess_pct REAL,
            max_drawdown_pct    REAL,
            -- P0-2（2026-11-03 全局优化路线图）：T+1 开盘可交易口径双轨列；
            -- tradable=0 纯指数/情绪口径（买不到），不计 edge
            t1_end_return_pct   REAL,
            t1_next_day_return_pct REAL,
            t1_max_drawdown_pct REAL,
            tradable            INTEGER DEFAULT 1,
            settled             INTEGER DEFAULT 0,
            evaluated_at        TEXT DEFAULT '',
            created_at          TEXT DEFAULT (datetime('now','localtime')),
            updated_at          TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(ts_code, signal_date)
        )
        """
    )
    radar_columns = {
        "signal_type": "TEXT DEFAULT 'etf_repair'",
        "instrument_type": "TEXT DEFAULT 'etf'",
        "board_code": "TEXT DEFAULT ''",
        "score": "REAL",
        "confidence": "REAL",
        "coverage": "REAL",
        "evidence": "TEXT DEFAULT ''",
        "invalidation": "TEXT DEFAULT ''",
        "snapshot_at": "TEXT DEFAULT ''",
        "sector_relative_pct": "REAL",
        "flow_3d_yi": "REAL",
        "large_order_net_yi": "REAL",
        "sector_up_ratio": "REAL",
        "day_returns": "TEXT DEFAULT ''",
        "max_return_pct": "REAL",
        "end_return_pct": "REAL",
        "next_day_return_pct": "REAL",
        "day_excess": "TEXT DEFAULT ''",
        "max_excess_pct": "REAL",
        "end_excess_pct": "REAL",
        "next_day_excess_pct": "REAL",
        "max_drawdown_pct": "REAL",
        "settled": "INTEGER DEFAULT 0",
        "evaluated_at": "TEXT DEFAULT ''",
        # P0-2（2026-11-03）：T+1 开盘双轨列 + 可交易标记（旧库 ALTER 幂等补列）
        "t1_end_return_pct": "REAL",
        "t1_next_day_return_pct": "REAL",
        "t1_max_drawdown_pct": "REAL",
        "tradable": "INTEGER DEFAULT 1",
    }
    if "radar_signals" in {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
        existing_radar = {row[1] for row in conn.execute("PRAGMA table_info(radar_signals)")}
        for name, definition in radar_columns.items():
            if name not in existing_radar:
                conn.execute(f"ALTER TABLE radar_signals ADD COLUMN {name} {definition}")
        # 2026-11-27 宪法第 2.2 条幂等对齐：板块指数/情绪姿态等非个股信号一律 tradable=0，
        # 修正历史遗留的 sector_mainline / 未结算 market_posture 默认 tradable=1 行
        conn.execute(
            "UPDATE radar_signals SET tradable=0 "
            "WHERE signal_type IN ('decision_verdict', 'contrarian_mainline', "
            "'market_posture', 'sector_mainline') AND (tradable IS NULL OR tradable != 0)"
        )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_radar_signals_date ON radar_signals(signal_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_radar_signals_role ON radar_signals(role, signal_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_radar_signals_type ON radar_signals(signal_type, signal_date)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sector_radar_history (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date     TEXT NOT NULL,
            snapshot_key   TEXT NOT NULL DEFAULT 'close',
            schema_version INTEGER DEFAULT 0,
            status         TEXT DEFAULT '',
            coverage       REAL DEFAULT 0,
            quality        REAL DEFAULT 0,
            generated_at   TEXT DEFAULT '',
            payload        TEXT NOT NULL,
            captured_at    TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(trade_date, snapshot_key)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sector_radar_history_date "
        "ON sector_radar_history(trade_date, snapshot_key)"
    )
    # 市场脉搏/板块决策历史：此处为最终列集的单一所有者（含判词/决策引擎的扩展列）
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS market_pulse_history (
            trade_date              TEXT PRIMARY KEY,
            up                      INTEGER NOT NULL DEFAULT 0,
            flat                    INTEGER NOT NULL DEFAULT 0,
            down                    INTEGER NOT NULL DEFAULT 0,
            amount_yi               REAL,
            amount_percentile       REAL,
            limit_up                INTEGER,
            limit_down              INTEGER,
            highest_board           INTEGER,
            multi_board_count       INTEGER,
            previous_limit_up_count INTEGER,
            promoted_count          INTEGER,
            promotion_rate          REAL,
            next_day_premium_pct    REAL,
            premium_sample_count    INTEGER NOT NULL DEFAULT 0,
            lianban_premium_pct     REAL,
            lianban_sample_count    INTEGER NOT NULL DEFAULT 0,
            operation_score         INTEGER,
            phase                   TEXT DEFAULT '',
            phase_source            TEXT DEFAULT '',
            plan_permission         TEXT DEFAULT '',
            plan_label              TEXT DEFAULT '',
            plan_max_position_pct   INTEGER,
            plan_source             TEXT DEFAULT '',
            data_source             TEXT DEFAULT '',
            posture_class           TEXT DEFAULT '',
            verdict_title           TEXT DEFAULT '',
            verdict_scope           TEXT DEFAULT '',
            zha_ban_count           INTEGER,
            zha_ban_rate            REAL,
            verdict_evidence        TEXT DEFAULT '',
            verdict_source          TEXT DEFAULT '',
            updated_at              TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sector_decision_history (
            trade_date     TEXT NOT NULL,
            sector         TEXT NOT NULL,
            decision_state TEXT NOT NULL,
            decision_label TEXT DEFAULT '',
            camp           TEXT DEFAULT '',
            updated_at     TEXT DEFAULT (datetime('now','localtime')),
            PRIMARY KEY (trade_date, sector)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS watchlist_stocks (
            code     TEXT PRIMARY KEY,
            name     TEXT DEFAULT '',
            industry TEXT DEFAULT '',
            added_at TEXT NOT NULL
        )
        """
    )
    # 席位显微镜（10-01-seat-scope）的人工跟踪名单：席位名即主键，
    # 旧库 CREATE IF NOT EXISTS 原样保留
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tracked_seats (
            name     TEXT PRIMARY KEY,
            added_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            note     TEXT DEFAULT ''
        )
        """
    )
    conn.execute(INTRADAY_ALERT_STATE_CREATE_SQL)
    conn.execute(INTRADAY_ALERT_RETRY_INDEX_SQL)
    conn.execute(MINUTE_BAR_ARCHIVE_CREATE_SQL)
    conn.execute(VWAP_FADE_SIGNALS_CREATE_SQL)
    # 2026-12-08 拍板：退潮日盘中真反转 5 闸试错解禁前瞻台账（统计诚实，攒满 50 日验证）
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS intraday_reversal_unlock_ledger (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date           TEXT NOT NULL UNIQUE,
            prev_phase           TEXT NOT NULL DEFAULT '',
            stage                TEXT NOT NULL DEFAULT 'watching',
            first_unlock_at      TEXT DEFAULT '',
            latest_status_at     TEXT DEFAULT '',
            revoked_at           TEXT DEFAULT '',
            revoke_reason        TEXT DEFAULT '',
            trial_cap_pct        REAL NOT NULL DEFAULT 16.7,
            main_net_yi          REAL,
            giveback_pct         REAL,
            force_gap_yi         REAL,
            sse50_pct_chg        REAL,
            broken_rate_pct      REAL,
            limit_up_count       INTEGER,
            limit_down_count     INTEGER,
            strong_sector_count  INTEGER,
            up_ratio_pct         REAL,
            snapshot_json        TEXT DEFAULT '{}',
            updated_at           TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    # 2026-12-09 拍板：选股跟踪单源实证法庭不可变前向快照账本（只追加、带 SHA-256 摘要）
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS screener_court_snapshots (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            snapshot_date    TEXT NOT NULL,
            contract_version TEXT NOT NULL,
            code_hash        TEXT NOT NULL DEFAULT '',
            total_trials     INTEGER NOT NULL DEFAULT 1,
            payload_json     TEXT NOT NULL,
            sha256_digest    TEXT NOT NULL,
            created_at       TEXT DEFAULT (datetime('now','localtime'))
        )
        """
    )
    # 2026-12-14 拍板（Shape B 唯一真源）：跨日作战计划（OpenClaw 22:00 写入，自动合并工作台 battle-plan + #31/#19）
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_battle_plans (
            plan_date         TEXT PRIMARY KEY,
            target_trade_date TEXT NOT NULL DEFAULT '',
            source_label      TEXT NOT NULL DEFAULT '',
            plan_json         TEXT NOT NULL DEFAULT '{}',
            raw_battle_md     TEXT NOT NULL DEFAULT '',
            updated_at        TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
        """
    )
    # 2026-12-14 拍板（宪法 §2 shadow 轨）：Plan A/B1/B2/C 盘中路由前瞻台账，攒满 50 交易日再审
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_plan_route_ledger (
            trade_date        TEXT NOT NULL,
            moment            TEXT NOT NULL,
            plan_date         TEXT NOT NULL DEFAULT '',
            route_code        TEXT NOT NULL,
            one_word_count    INTEGER NOT NULL DEFAULT 0,
            invalidated_count INTEGER NOT NULL DEFAULT 0,
            triggered_count   INTEGER NOT NULL DEFAULT 0,
            avoid_blocked     INTEGER NOT NULL DEFAULT 0,
            snapshot_json     TEXT NOT NULL DEFAULT '{}',
            recorded_at       TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            PRIMARY KEY (trade_date, moment)
        )
        """
    )
    ensure_news_tables(conn)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    conn.close()
