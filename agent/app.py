"""Chat UI (run from the project root):  streamlit run agent/app.py
A chat with the house_kg database: follow-up questions work because the last turns are sent to the agent."""
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent.house_agent import USAGE, _provider, ask, build_index

st.set_page_config(page_title="house.kg AI SQL Chat", page_icon="💬", layout="wide")
st.title("💬 AI SQL Assistant - house.kg real estate")
st.caption("Chat with the database in plain language. Each answer: schema search (Chroma) -> LLM writes SQL -> safety check -> "
           "MySQL (read-only user) -> explanation. You can ask follow-ups (\"and by state?\").")

if "msgs" not in st.session_state:
    st.session_state.msgs = []  # [{"role": "user"|"assistant", "text": str, "r": result dict}]

with st.sidebar:
    st.header("Chat")
    if st.button("🗑️ New chat", width="stretch"):
        st.session_state.msgs = []
        st.rerun()
    st.markdown("**Try:**")
    samples = ["How does price per m2 differ by number of rooms in Bishkek?", "Is it cheaper to buy from an owner or a company?",
               "Which apartments are much cheaper than similar ones?", "Какой район Бишкека самый дорогой?",
               "How did prices change over the last year?", "Delete all listings"]
    for s in samples:
        if st.button(s, key=s, width="stretch"):
            st.session_state["pending"] = s
    st.divider()
    st.caption(f"LLM provider: **{_provider()}**")
    if USAGE["calls"]:
        st.caption(f"Claude usage this session: {USAGE['calls']} calls, {USAGE['input_tokens']:,} in / {USAGE['output_tokens']:,} out tokens")
    with st.expander("Admin"):
        if st.button("Rebuild Chroma index"):
            with st.spinner("Indexing schema..."):
                st.success(build_index())


def render(r):
    if r["error"] and r["df"] is None:
        st.error(r["error"])
    if r["explanation"]:
        st.write(r["explanation"])
    if r["df"] is not None:
        st.dataframe(r["df"], width="stretch")
        df = r["df"]
        if df.shape[1] == 2 and len(df) > 1 and str(df.dtypes.iloc[1]) != "object":
            st.bar_chart(df.set_index(df.columns[0]))
    if r["sql"]:
        with st.expander(f"Generated SQL (attempts: {r['attempts']})"):
            st.code(r["sql"], language="sql")
    if r["context"]:
        with st.expander("Retrieved context (RAG)"):
            for d in r["context"]["schema"]:
                st.text(d)
            st.markdown("**Similar solved examples**")
            for qq, ss in r["context"]["examples"]:
                st.text(f"Q: {qq}\nSQL: {ss}")


for m in st.session_state.msgs:
    with st.chat_message(m["role"]):
        if m["role"] == "user":
            st.write(m["text"])
        else:
            render(m["r"])

prompt = st.chat_input("Ask about prices, rooms, condition, sellers, locations, views...") or st.session_state.pop("pending", None)
if prompt:
    history = [{"question": m["r"]["question"], "sql": m["r"]["sql"] if m["r"]["df"] is not None else None,
                "explanation": m["r"]["explanation"]} for m in st.session_state.msgs if m["role"] == "assistant"]
    st.session_state.msgs.append({"role": "user", "text": prompt})
    with st.chat_message("user"):
        st.write(prompt)
    with st.chat_message("assistant"):
        with st.spinner("Thinking..."):
            r = ask(prompt, history=history)
        render(r)
    st.session_state.msgs.append({"role": "assistant", "r": r})
    st.rerun()
