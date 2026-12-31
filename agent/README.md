# AI agent (text-to-SQL) for the house_kg database

Ask a question in plain language (English / Russian) and the agent answers from the MySQL database.

```
question -> Chroma (schema RAG + similar solved examples) -> Claude writes SQL
         -> validate_sql (SELECT only) -> MySQL read-only user -> hide private columns -> Claude explains the result
```

## Files
| File | What it is |
|---|---|
| `schema_descriptions.json` | Text description of every table, column, view and the business rules (what goes into Chroma) |
| `example_queries.json` | 18 solved "question -> SQL" pairs (few-shot examples, also in Chroma) |
| `house_agent.py` | The agent: connection, safety checks, Chroma index, retrieval, LLM calls, `ask()` |
| `text_to_sql_agent.ipynb` | Notebook with the live demo (index, retrieval, 4 business problems, safety, chat) |
| `app.py` | Web chat: `streamlit run agent/app.py` |
| `run_tests.py` | Builds the index and runs 16 test questions -> `test_results.txt` |
| `chroma_db/` | Vector database, created on first run (not on GitHub) |

## Run on your laptop
1. Deploy the database (steps in the main README) and create the **read-only** user: `sql/05_readonly_user.example.sql`.
2. Copy `.env.example` to `.env`; fill `MYSQL_RO_USER`, `MYSQL_RO_PASSWORD` and **your own** `ANTHROPIC_API_KEY`.
3. `python -m pip install -r requirements.txt`
4. `python agent/run_tests.py` (index + tests) or `streamlit run agent/app.py` (chat) or open the notebook.

## Safety (4 layers)
1. MySQL user has only `SELECT, EXECUTE` -> even a bad query cannot change data.
2. `validate_sql`: exactly one statement, must start with SELECT/WITH, forbidden words (DROP, DELETE, UPDATE, INSERT, ...), forced `LIMIT`.
3. Session is `READ ONLY` with a 20 second query timeout.
4. Columns `address`, `latitude`, `longitude`, `user_id` are removed from every result (privacy of private owners).
The prompt also tells the model to refuse questions the data cannot answer (price history, profit, personal data).

## Known limits
- One snapshot (2026-09-08): no price trends. Asking prices, not sale prices.
- Neighbourhood of Bishkek is parsed from free-text `address` (approximate).
- The LLM can still write a wrong query: always look at the shown SQL.
