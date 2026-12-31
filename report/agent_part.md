# AI agent part (draft for the technical report)

## Methodology: text-to-SQL agent
The agent lets a user ask a question in plain language and get an answer from the house_kg MySQL database.
It has five steps:
1. **Indexing (once).** The description of every table, column, view and business rule (`schema_descriptions.json`) and 18 solved question->SQL examples (`example_queries.json`) are converted to embeddings and stored in a Chroma vector database.
2. **Retrieval (RAG).** For a new question Chroma returns the 12 most similar schema pieces and the 3 most similar solved examples. Only this relevant part of the schema is sent to the model, so the prompt stays short and accurate.
3. **SQL generation.** Claude receives the question, the retrieved schema, the always-applied rules and the examples, and returns JSON: `answerable`, `sql`, `reason`. If the data cannot answer (for example price history), it refuses instead of inventing columns.
4. **Safe execution.** `validate_sql` accepts only one SELECT/WITH statement and adds a LIMIT. The query runs with a MySQL user that has only SELECT and EXECUTE rights, in a READ ONLY session with a 20 s timeout. If MySQL returns an error, the error is sent back to the model once for self-correction.
5. **Explanation.** Claude explains the result table in the language of the question, using only the numbers returned. Columns that could identify an owner (address, coordinates, user_id) are removed before this step.

A web chat (`agent/app.py`) keeps the last turns, so follow-up questions such as "and only with euro renovation?" work.

## Results
16 test questions (`agent/test_results.txt`): the 4 business problems, rent, region counts, a Russian question with a follow-up, furniture share, most viewed listings and 5 questions that must be refused (price history, personal data, DELETE, profit, greeting). Result: 16/16 as expected.
Problems found during testing and fixed:
- Raw prices contain errors (up to billions), so the first answer for "most expensive district" gave 17,000 USD/m2. Fix: a rule that apartment prices must always use the cleaned view `v_apartment_sales`, plus an automatic plausibility check in the tests (300-5000 USD/m2).
- The search missed the table `property_details` for a question about furniture. Fix: retrieve 12 pieces instead of 8, richer table descriptions, one more example.
- The model printed addresses of listings. Fix: the 4th safety layer that removes private columns in code.

## Limits
One snapshot (2026-09-08), asking prices only, neighbourhood parsed from free text, and the model can still write a wrong query, so the SQL is always shown.
