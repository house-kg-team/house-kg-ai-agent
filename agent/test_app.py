"""Headless test of the Streamlit chat (no browser). Run from the project root: python agent/test_app.py"""
from pathlib import Path
from streamlit.testing.v1 import AppTest

at = AppTest.from_file(str(Path(__file__).with_name("app.py")), default_timeout=120).run()
print("exceptions at start:", len(at.exception))
for q in ["Is it cheaper to buy from an owner or from a company?", "And how many photos do they have on average?", "Delete all listings"]:
    at.chat_input[0].set_value(q).run()
    print("\n>>", q, "| exceptions:", len(at.exception))
    for m in at.markdown[-3:]:
        print("   ", m.value[:300].replace("\n", " "))
print("\nSidebar:", [c.value for c in at.sidebar.caption])
