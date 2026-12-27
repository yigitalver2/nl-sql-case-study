"""Streamlit sohbet arayüzü.

    streamlit run ui/app.py                     # repodaki ecommerce_dev.db
    streamlit run ui/app.py -- --db baska.db    # başka bir veritabanı

Arayüz veritabanına ya da dil modeline doğrudan erişmez; her soru için bir
`Assistant` açar ve yalnızca `Assistant.ask()` çağırır. Böylece CLI'daki bütün
güvenlik katmanları burada da geçerlidir. İnteraktif kipte çalışır: makul bir
varsayılan yoksa netleştirme sorusu sorulur, kullanıcının cevabı ilk soruyla
birleştirilip yeniden sorulur.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# `streamlit run ui/app.py` betiğin klasörünü sys.path'e ekler; proje kökü de gerekir
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from nl2sql.assistant import Assistant  # noqa: E402
from nl2sql.cli import default_llm_factory  # noqa: E402
from nl2sql.config import UI_DB, ConfigError, Settings  # noqa: E402
from nl2sql.db.connection import DatabaseOpenError  # noqa: E402
from nl2sql.env import load_dotenv  # noqa: E402
from nl2sql.llm.base import LLMConfigError  # noqa: E402
from ui.presenter import CLARIFY, compose_followup, present  # noqa: E402

def _default_db() -> str:
    """`-- --db` verilmişse o, yoksa proje kökündeki varsayılan veritabanı."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--db")
    args, _ = parser.parse_known_args(sys.argv[1:])
    if args.db:
        return args.db
    return str(PROJECT_ROOT / UI_DB)


def default_assistant_factory(db_path: str) -> Assistant:
    load_dotenv(PROJECT_ROOT / ".env")
    settings = Settings.from_env()
    return Assistant(db_path, default_llm_factory(settings), settings, interactive=True)


def _ask(question: str) -> dict | None:
    factory = st.session_state.get("assistant_factory", default_assistant_factory)
    try:
        with factory(st.session_state.db_path) as assistant:
            return assistant.ask(question)
    except (DatabaseOpenError, ConfigError, LLMConfigError) as e:
        st.session_state.setup_error = str(e)
        return None


# Sohbet düzeni: kullanıcı mesajları sağda, asistanınkiler solda
_CHAT_CSS = """
<style>
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
    flex-direction: row-reverse;
    text-align: right;
}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"])
    [data-testid="stChatMessageContent"] {
    display: flex;
    justify-content: flex-end;
}
</style>
"""


def _render(view) -> None:
    st.markdown(view.answer)

    if view.assumptions:
        st.caption("Varsayımlar: " + " ".join(view.assumptions))
    if view.truncated:
        st.caption("Sonuç satır limitiyle kesildi.")
    if view.sql:
        with st.expander("SQL ve sonuç tablosu"):
            st.code(view.sql, language="sql")
            if view.rows:
                st.dataframe(pd.DataFrame(view.rows, columns=view.columns or None), hide_index=True)
            elif view.rows is not None:
                st.caption("Sorgu satır döndürmedi.")
    if view.meta_line:
        st.caption(view.meta_line)


def main() -> None:
    st.set_page_config(page_title="Kuzey Market Asistanı", page_icon="📊")
    state = st.session_state
    state.setdefault("messages", [])
    state.setdefault("db_path", _default_db())
    state.setdefault("pending_clarification", None)
    state.setdefault("setup_error", None)

    st.markdown(_CHAT_CSS, unsafe_allow_html=True)

    title, clear = st.columns([4, 1], vertical_alignment="center")
    title.title("Kuzey Market Asistanı")
    if clear.button("Sohbeti temizle", key="clear", use_container_width=True):
        state.messages, state.pending_clarification = [], None

    st.caption("Satış, sipariş, ürün, müşteri ve iade verisi hakkında Türkçe soru sorun.")

    for message in state.messages:
        with st.chat_message(message["role"]):
            if message["role"] == "user":
                st.markdown(message["text"])
            else:
                _render(message["view"])

    question = st.chat_input("Sorunuzu yazın")
    if not question:
        if state.setup_error:
            st.error(state.setup_error)
        return

    asked = question
    if state.pending_clarification:
        asked = compose_followup(state.pending_clarification, question)
    state.messages.append({"role": "user", "text": question})
    with st.chat_message("user"):
        st.markdown(question)

    state.setup_error = None
    with st.chat_message("assistant"):
        with st.spinner("Cevap hazırlanıyor…"):
            result = _ask(asked)
        if result is None:
            st.error(state.setup_error)
            state.messages.pop()
            return
        view = present(result)
        _render(view)
    state.messages.append({"role": "assistant", "view": view, "result": result})
    state.pending_clarification = asked if view.kind == CLARIFY else None


main()
