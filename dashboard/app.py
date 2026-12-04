"""GitHub Signal Platform — Portfolio Dashboard"""

import streamlit as st
import duckdb
import pandas as pd
import os

st.set_page_config(
    page_title="GitHub Signal Platform",
    page_icon="📊",
    layout="wide",
)


# ============================================================
# DuckDB connection — reads directly from MinIO (local)
# or from S3 (when deployed; use env vars)
# ============================================================
@st.cache_resource
def get_db():
    con = duckdb.connect()
    con.execute(f"""
        INSTALL httpfs; LOAD httpfs;
        CREATE OR REPLACE SECRET minio_s3 (
            TYPE S3,
            KEY_ID '{os.getenv("S3_ACCESS_KEY", "ghsignal")}',
            SECRET '{os.getenv("S3_SECRET_KEY", "ghsignal_dev_password")}',
            REGION 'us-east-1',
            ENDPOINT '{os.getenv("S3_ENDPOINT", "localhost:9000")}',
            URL_STYLE 'path',
            USE_SSL false
        );
    """)
    return con


con = get_db()

SILVER = "read_parquet('s3://github-signal-raw/silver/events/*.parquet')"
GOLD_TRENDING = "read_parquet('s3://github-signal-raw/gold/trending_repos/*.parquet')"
GOLD_AUTHENTIC = (
    "read_parquet('s3://github-signal-raw/gold/authentic_trending/*.parquet')"
)


@st.cache_data(ttl=3600)
def q(sql: str) -> pd.DataFrame:
    return con.execute(sql).fetchdf()


# ============================================================
# Sidebar nav
# ============================================================
st.sidebar.title("GitHub Signal Platform")
st.sidebar.markdown(
    "An end-to-end data engineering project. "
    "[Repo on GitHub](https://github.com/danexpress/github-signal-platform)"
)
page = st.sidebar.radio(
    "Pages",
    [
        "Overview",
        "F1: Raw Velocity Is Noise",
        "F2: Automation Bombing",
        "F3: Reputation + Diversity",
    ],
)

# ============================================================
# OVERVIEW PAGE
# ============================================================
if page == "Overview":
    st.title("GitHub Signal Platform")
    st.markdown(
        "An end-to-end lakehouse pipeline that ingests GitHub's public event "
        "firehose, processes it through a medallion architecture, and surfaces "
        "actionable OSS intelligence signals — with three documented findings "
        "about why naive trending detection fails."
    )

    col1, col2, col3, col4 = st.columns(4)

    stats = q(f"""
        SELECT
            COUNT(*) AS events,
            COUNT(DISTINCT repo_id) AS repos,
            COUNT(DISTINCT actor_id) AS actors,
            SUM(CASE WHEN actor_is_bot THEN 1 ELSE 0 END)::DOUBLE / COUNT(*) AS bot_share
        FROM {SILVER}
    """).iloc[0]

    col1.metric("Events ingested", f"{int(stats.events):,}")
    col2.metric("Unique repos", f"{int(stats.repos):,}")
    col3.metric("Unique actors", f"{int(stats.actors):,}")
    col4.metric("Bot share", f"{stats.bot_share * 100:.1f}%")

    st.markdown("### Architecture")
    st.code(
        """
    GH Archive (public firehose)
         │
         ▼
    Bronze — raw Parquet, partitioned by hour (MinIO)
         │ Python ingestion with Postgres metadata
         ▼
    Silver — typed, deduped, bot-flagged (dbt-duckdb)
         │
         ▼
    Gold — trending & reputation-weighted (dbt-duckdb)
         │
         ▼
    This dashboard (Streamlit + DuckDB)
    """,
        language="text",
    )

    st.markdown("### The Findings (click sidebar)")
    st.markdown("""
    - **F1** — Raw star counts are noise. Drive-by stars dominate.
    - **F2** — Event-weighted scoring fixes F1 but introduces automation bombing.
    - **F3** — Reputation + diversity cap beats both. Still limited by 24h window.
    """)

# ============================================================
# F1 PAGE
# ============================================================
elif page == "F1: Raw Velocity Is Noise":
    st.title("F1 — Raw Star Velocity Is Noise, Not Signal")
    st.caption(
        "The naive trending metric surfaces drive-by interest, not meaningful work."
    )

    st.markdown("### Top 10 repos by raw star count (24h window)")
    top_raw = q(f"""
        SELECT repo_name, COUNT(*) AS stars
        FROM {SILVER}
        WHERE event_type = 'WatchEvent' AND actor_is_bot = false
        GROUP BY repo_name
        ORDER BY stars DESC
        LIMIT 10
    """)
    st.dataframe(top_raw, use_container_width=True, hide_index=True)
    st.caption("None of these are recognized OSS projects. Obscure repos dominate.")

    st.markdown("### Known high-signal repos in the same window")
    known = q(f"""
        SELECT repo_name, COUNT(*) AS stars
        FROM {SILVER}
        WHERE event_type = 'WatchEvent'
          AND actor_is_bot = false
          AND (repo_name LIKE 'anthropics/%' OR repo_name LIKE 'microsoft/%'
            OR repo_name LIKE 'openai/%' OR repo_name LIKE 'huggingface/%'
            OR repo_name LIKE 'vercel/%')
        GROUP BY repo_name
        ORDER BY stars DESC
        LIMIT 15
    """)
    st.bar_chart(known.set_index("repo_name")["stars"])
    st.caption(
        "Known heavyweights got 1-12 stars in the same window. "
        "Raw velocity put them below Niko1221/Strata."
    )

    st.markdown("### Takeaway")
    st.info(
        "Raw star velocity measures casual interest, not meaningful engagement. "
        "Any OSS trending product using this metric will mislead users."
    )

# ============================================================
# F2 PAGE
# ============================================================
elif page == "F2: Automation Bombing":
    st.title("F2 — Event Weighting Fixes F1 But Introduces A New Pathology")
    st.caption("Weighting stars/forks/PRs filters drive-by noise — but now bots win.")

    st.markdown("### Top 10 by weighted trending score")
    top_weighted = q(f"""
        SELECT repo_name, trending_score, stars, forks, pr_opens,
               issue_opens, releases, pr_reviews, is_stars_only
        FROM {GOLD_TRENDING}
        ORDER BY trending_score DESC
        LIMIT 10
    """)
    st.dataframe(top_weighted, use_container_width=True, hide_index=True)
    st.caption(
        "Release bots (40 releases, 0 human engagement) and bulk-PR automation "
        "now dominate. 3 of 10 look genuinely human-driven."
    )

    st.markdown("### Takeaway")
    st.info(
        "Event-type weighting cannot distinguish human activity from automated "
        "volume. Need to weight by WHO is doing the action."
    )

# ============================================================
# F3 PAGE
# ============================================================
elif page == "F3: Reputation + Diversity":
    st.title("F3 — Diversity-Capped Reputation Weighting")
    st.caption(
        "Cap each actor's contribution per repo. Forces real trending "
        "to require multiple distinct engaged users."
    )

    st.markdown("### Top 15 by authentic trending score")
    top_authentic = q(f"""
        SELECT repo_name, authentic_score, unique_actors,
               avg_actor_reputation, top_actor_share, total_events
        FROM {GOLD_AUTHENTIC}
        ORDER BY authentic_score DESC
        LIMIT 15
    """)
    st.dataframe(top_authentic, use_container_width=True, hide_index=True)
    st.caption("NousResearch, PostHog, microsoft/winget-pkgs now surface.")

    st.markdown("### Where F2's top 10 landed")
    f2_repos = [row["repo_name"] for _, row in q(f"""
        SELECT repo_name FROM {GOLD_TRENDING}
        ORDER BY trending_score DESC LIMIT 10
    """).iterrows()]
    repos_str = "', '".join(f2_repos)
    comparison = q(f"""
        WITH ranked AS (
            SELECT repo_name, authentic_score,
                   ROW_NUMBER() OVER (ORDER BY authentic_score DESC) AS rank
            FROM {GOLD_AUTHENTIC}
        )
        SELECT repo_name, rank, authentic_score
        FROM ranked WHERE repo_name IN ('{repos_str}')
        ORDER BY rank NULLS LAST
    """)
    st.dataframe(comparison, use_container_width=True, hide_index=True)
    st.caption("Automation-bomb repos crashed from top 10 to rank >1000.")

    st.markdown("### Reputation by rank tier")
    tier = q(f"""
        WITH ranks AS (
            SELECT repo_name,
                   ROW_NUMBER() OVER (ORDER BY authentic_score DESC) AS rank
            FROM {GOLD_AUTHENTIC}
        )
        SELECT
            CASE
                WHEN rank <= 10 THEN '1. top 10'
                WHEN rank <= 100 THEN '2. top 100'
                WHEN rank <= 1000 THEN '3. top 1k'
                ELSE '4. long tail'
            END AS tier,
            ROUND(AVG(a.avg_actor_reputation)::numeric, 3) AS avg_reputation,
            COUNT(*) AS repos
        FROM {GOLD_AUTHENTIC} a
        JOIN ranks r USING (repo_name)
        GROUP BY 1 ORDER BY 1
    """)
    st.bar_chart(tier.set_index("tier")["avg_reputation"])
    st.caption(
        "Top-ranked repos have higher average actor reputation. "
        "Signal concentrates at the top; noise lives in the long tail."
    )

    st.markdown("### Takeaway — and the honest limit")
    st.info(
        "Three progressive approaches, three honest limits. The diversity cap "
        "is doing more work than reputation here — most actors are unenriched, "
        "falling to a baseline score. A 7-30 day data window would let reputation "
        "signal accumulate more meaningfully. See findings.md for the full write-up."
    )
