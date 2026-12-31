"""Text-to-SQL agent for the house_kg database.
Pipeline: question -> Chroma (schema RAG + similar solved examples) -> LLM writes SQL -> validate (SELECT only)
-> run with the READ-ONLY MySQL user -> LLM explains the result.
Used by the notebook (text_to_sql_agent.ipynb), by run_tests.py and by app.py (chat)."""
import json
import os
import re
from pathlib import Path

import chromadb
import pandas as pd
import pymysql
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
load_dotenv(ROOT / ".env")
CHROMA_PATH = str(HERE / "chroma_db")  # ignored by git
DESCRIPTIONS = json.loads((HERE / "schema_descriptions.json").read_text(encoding="utf-8"))
EXAMPLES = [(e["question"], e["sql"]) for e in json.loads((HERE / "example_queries.json").read_text(encoding="utf-8"))]
DB = os.getenv("MYSQL_DATABASE", "house_kg")


# ---------- 1. MySQL: the agent connects ONLY with the read-only user ----------
def connect():
    user, password = os.getenv("MYSQL_RO_USER"), os.getenv("MYSQL_RO_PASSWORD")
    if not user or password is None:
        raise RuntimeError("Set MYSQL_RO_USER and MYSQL_RO_PASSWORD in .env (read-only user, see sql/05_readonly_user.example.sql).")
    conn = pymysql.connect(host=os.getenv("MYSQL_HOST", "localhost"), port=int(os.getenv("MYSQL_PORT", 3306)),
                           user=user, password=password, database=DB, charset="utf8mb4")
    with conn.cursor() as cur:
        cur.execute("SET SESSION TRANSACTION READ ONLY")
        cur.execute("SET SESSION MAX_EXECUTION_TIME = 20000")  # stop queries longer than 20 s
    return conn


def run_sql(sql):
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            cols = [c[0] for c in cur.description]
            return pd.DataFrame(cur.fetchall(), columns=cols)
    finally:
        conn.close()


PRIVATE_COLUMNS = {"address", "latitude", "longitude", "user_id"}  # location of private owners must never be shown


def hide_private_columns(df):
    """3rd layer of privacy: drop columns that can locate or identify a person. Returns (df, list of hidden names)."""
    hidden = [c for c in df.columns if str(c).lower() in PRIVATE_COLUMNS]
    return df.drop(columns=hidden), hidden


# ---------- 2. SQL safety check (2nd layer; the 1st layer is the read-only MySQL user) ----------
FORBIDDEN = re.compile(r"\b(insert|update|delete|drop|alter|create|truncate|replace|grant|revoke|call|load|outfile|dumpfile|"
                       r"sleep|benchmark|load_file|handler|lock|unlock|set|rename|use|into)\b", re.I)


def validate_sql(sql, max_rows=200):
    s = re.sub(r"/\*.*?\*/|--[^\n]*", " ", sql, flags=re.S).strip().rstrip(";").strip()
    no_strings = re.sub(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"", "''", s)  # text inside quotes is not code
    if ";" in no_strings:
        raise ValueError("Only one SQL statement is allowed.")
    if not re.match(r"(?is)^(select|with)\b", s):
        raise ValueError("Only SELECT queries are allowed.")
    bad = FORBIDDEN.search(no_strings)
    if bad:
        raise ValueError(f"Forbidden keyword in SQL: {bad.group(0).upper()}")
    if not re.search(r"\blimit\s+\d+", s, re.I):
        s += f" LIMIT {max_rows}"
    return s


# ---------- 3. Chroma: schema RAG ----------
def _schema_documents():
    """(id, text, metadata) for every piece of schema knowledge: tables, relationships, views, rules, general info."""
    docs = [("about", "About the database: " + DESCRIPTIONS["about"], {"kind": "about", "name": "about"})]
    conn = connect()
    cur = conn.cursor()
    for t, info in DESCRIPTIONS["tables"].items():
        cur.execute("SELECT column_name, column_type, column_key FROM information_schema.columns "
                    "WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position", (DB, t))
        lines = [f"- {n} {ty}{' PRIMARY KEY' if k == 'PRI' else ''}: {info['columns'].get(n, '')}" for n, ty, k in cur.fetchall()]
        docs.append((f"table_{t}", f"Table {t}: {info['description']}\nColumns:\n" + "\n".join(lines), {"kind": "table", "name": t}))
    cur.execute("SELECT table_name, column_name, referenced_table_name, referenced_column_name FROM information_schema.key_column_usage "
                "WHERE table_schema=%s AND referenced_table_name IS NOT NULL", (DB,))
    for t, c, rt, rc in cur.fetchall():
        docs.append((f"fk_{t}_{c}", f"Relationship: {t}.{c} is a foreign key to {rt}.{rc}. Join with: JOIN {rt} ON {rt}.{rc} = {t}.{c}",
                     {"kind": "relationship", "name": f"{t}.{c}"}))
    cur.close()
    conn.close()
    docs += [(f"view_{v}", f"View {v}: {d}", {"kind": "view", "name": v}) for v, d in DESCRIPTIONS["views"].items()]
    docs += [(f"rule_{i}", "Rule: " + r, {"kind": "rule", "name": f"rule{i}"}) for i, r in enumerate(DESCRIPTIONS["rules"])]
    return docs


def build_index():
    """Indexing (once): schema docs + question->SQL examples -> embeddings -> Chroma."""
    client = chromadb.PersistentClient(path=CHROMA_PATH)
    for name in ("schema", "examples"):
        try:
            client.delete_collection(name)
        except Exception:
            pass
    schema = client.create_collection("schema", metadata={"hnsw:space": "cosine"})
    ids, texts, metas = zip(*_schema_documents())
    schema.add(ids=list(ids), documents=list(texts), metadatas=list(metas))
    ex = client.create_collection("examples", metadata={"hnsw:space": "cosine"})
    ex.add(ids=[f"ex{i}" for i in range(len(EXAMPLES))], documents=[q for q, _ in EXAMPLES],
           metadatas=[{"sql": s} for _, s in EXAMPLES])
    return {"schema_docs": schema.count(), "examples": ex.count()}


def retrieve(question, k_schema=12, k_examples=3):
    """Querying: embed the question, return top-k schema pieces and top-k similar solved examples."""
    client = chromadb.PersistentClient(path=CHROMA_PATH)
    s = client.get_collection("schema").query(query_texts=[question], n_results=k_schema, where={"kind": {"$ne": "rule"}})
    e = client.get_collection("examples").query(query_texts=[question], n_results=k_examples)
    return s["documents"][0], [(q, m["sql"]) for q, m in zip(e["documents"][0], e["metadatas"][0])]


# ---------- 4. LLM (Claude if ANTHROPIC_API_KEY is set, otherwise Gemini; force with LLM_PROVIDER) ----------
USAGE = {"calls": 0, "input_tokens": 0, "output_tokens": 0}  # Claude token counter (watch the API budget)


def _provider():
    p = os.getenv("LLM_PROVIDER", "").lower()
    return p or ("claude" if os.getenv("ANTHROPIC_API_KEY") else "gemini")


def ask_llm(prompt, json_mode=False):
    if _provider() == "claude":
        import anthropic  # reads ANTHROPIC_API_KEY from the environment
        msg = anthropic.Anthropic().messages.create(model=os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5"), max_tokens=2000,
                                                    messages=[{"role": "user", "content": prompt}])
        USAGE["calls"] += 1
        USAGE["input_tokens"] += msg.usage.input_tokens
        USAGE["output_tokens"] += msg.usage.output_tokens
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")  # skip thinking blocks
    if _provider() == "gemini":
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        cfg = types.GenerateContentConfig(response_mime_type="application/json") if json_mode else None
        return client.models.generate_content(model=os.getenv("GEMINI_MODEL", "gemini-3.6-flash"), contents=prompt, config=cfg).text
    raise ValueError(f"Unknown LLM_PROVIDER: {_provider()}")


def _json(text):
    return json.loads(re.search(r"\{.*\}", text, re.S).group(0))


def _history_text(history):
    """Last turns of the chat as short text, so follow-up questions ("and only 2 rooms?") can be understood."""
    lines = []
    for h in (history or [])[-4:]:
        lines.append(f"User: {h['question']}")
        if h.get("sql"):
            lines.append(f"SQL used: {h['sql'][:600]}")
        if h.get("explanation"):
            lines.append(f"Answer: {h['explanation'][:400]}")
    return "\n".join(lines)


def _sql_prompt(question, schema_docs, examples, error=None, prev_sql=None, history=None):
    ex = "\n\n".join(f"Q: {q}\nSQL: {s}" for q, s in examples)
    p = f"""You are a MySQL 8 expert. Write ONE read-only SQL query that answers the question, using ONLY the tables, columns and views below.

DATABASE RULES (always apply):
{chr(10).join("- " + r for r in DESCRIPTIONS["rules"])}

DATABASE KNOWLEDGE (found by search for this question):
{chr(10).join(schema_docs)}

SOLVED EXAMPLES:
{ex}

CONVERSATION SO FAR (the new question may be a follow-up, e.g. "and only for 2 rooms?"; then reuse the previous SQL and change it):
{_history_text(history) or "(none)"}

SQL RULES: only SELECT or WITH; no semicolon; MySQL syntax; add LIMIT (max 100) unless the question needs an aggregate; use clear column aliases.
If the data cannot answer the question (e.g. price trends over time, profit, final sale prices, data about people), do NOT invent columns: return answerable=false.
If the message is not a data question (greeting, thanks, "what can you do"), return answerable=false and answer it briefly in "reason".
Write "reason" in the SAME LANGUAGE as the question; if the data cannot answer, say what the database CAN answer (Kyrgyzstan real estate listings from house.kg, snapshot 2026-09-08: prices, rooms, condition, features, sellers, locations, views).
Reply ONLY with JSON: {{"answerable": true/false, "sql": "<query or empty>", "reason": "<one short sentence>"}}

QUESTION: {question}"""
    if error:
        p += f"\n\nYour previous SQL failed.\nPrevious SQL: {prev_sql}\nMySQL error: {error}\nFix it."
    return p


def ask(question, max_attempts=2, history=None):
    """Full pipeline. history = previous turns [{question, sql, explanation}] (chat mode).
    Returns dict: question, context, sql, df, explanation, error, attempts."""
    out = {"question": question, "hidden": [], "context": None, "sql": None, "df": None, "explanation": None, "error": None, "attempts": 0}
    try:
        last = history[-1]["question"] if history else ""
        schema_docs, examples = retrieve((last + " " + question).strip())
        out["context"] = {"schema": schema_docs, "examples": examples}
        error = prev = None
        for attempt in range(1, max_attempts + 1):
            out["attempts"] = attempt
            plan = _json(ask_llm(_sql_prompt(question, schema_docs, examples, error, prev, history), json_mode=True))
            if not plan.get("answerable") or not plan.get("sql"):
                out["explanation"] = plan.get("reason") or "I cannot answer this with the data in the database."
                return out
            try:
                sql = validate_sql(plan["sql"])
                out["sql"] = sql
                out["df"], hidden = hide_private_columns(run_sql(sql))
                out["hidden"] = hidden
                break
            except Exception as e:  # validation or MySQL error -> give it back to the LLM once
                error, prev = str(e), plan["sql"]
                out["sql"], out["df"], out["error"] = plan["sql"], None, error
        if out["df"] is None:
            return out
        out["error"] = None
        sample = out["df"].head(20).to_csv(index=False)
        out["explanation"] = ask_llm(
            f"Question: {question}\nSQL that was run (its WHERE/JOIN conditions are the filters applied): {out['sql']}\nSQL result (first rows, CSV):\n{sample}\n"
            "Explain the answer in 2-4 sentences. Write in the language of the Question line only (ignore the language of the SQL and the data). Use only numbers shown above; "
            "prices are asking prices in US dollars (USD). Do not invent anything.")
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out
