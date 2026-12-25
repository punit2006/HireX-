"""HireX: Smart AI Hiring Assistant (Streamlit application)."""

import os
import re
import signal
import uuid

import streamlit as st
from dotenv import load_dotenv

from api.core.cache import response_cache
from api.core.feature_flags import (
    is_markdown_export_enabled,
    is_rate_limit_enabled,
    is_thinking_questions_enabled,
)
from api.core.llm_client import AVAILABLE_MODELS, DEFAULT_MODEL, LLMError, query_llm
from api.core.logging_config import get_logger
from api.core.observability import init_observability, latency_tracker
from api.core.prompts import (
    generate_question_only_prompt,
    generate_solution_only_prompt,
    generate_thinking_prompt,
    get_info_prompt,
    get_intro_prompt,
)
from api.core.rate_limiter import RateLimitExceeded, rate_limiter

load_dotenv()
init_observability()
logger = get_logger("hirex.app")


def _handle_sigterm(signum, frame) -> None:  # pragma: no cover
    logger.info(
        "Received SIGTERM, shutting down gracefully", extra={"event": "sigterm"}
    )


try:
    signal.signal(signal.SIGTERM, _handle_sigterm)
except (ValueError, OSError):
    # Signal handlers can only be registered on the main thread
    pass

st.set_page_config(
    page_title="HireX AI Assistant",
    page_icon="👩‍💼",
    layout="centered",
)

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_PATTERN = re.compile(r"^[+\d\s().-]{7,20}$")


def inject_custom_css(theme_mode: str) -> None:
    """Inject responsive CSS with theme tokens, skeleton loaders, and reduced-motion."""
    dark_vars = """
        --hx-bg-card: #1e293b;
        --hx-border: #334155;
        --hx-skeleton-base: #334155;
        --hx-skeleton-shine: #475569;
    """
    light_vars = """
        --hx-bg-card: #f8fafc;
        --hx-border: #e2e8f0;
        --hx-skeleton-base: #e2e8f0;
        --hx-skeleton-shine: #f1f5f9;
    """
    if theme_mode == "Dark":
        theme_css = f":root {{ {dark_vars} }}"
    elif theme_mode == "Light":
        theme_css = f":root {{ {light_vars} }}"
    else:
        theme_css = f"""
        :root {{ {light_vars} }}
        @media (prefers-color-scheme: dark) {{
            :root {{ {dark_vars} }}
        }}
        """

    st.markdown(
        f"""
        <style>
        {theme_css}
        .hx-fade-in {{
            animation: hxFadeIn 0.22s ease-out;
        }}
        @keyframes hxFadeIn {{
            from {{ opacity: 0; transform: translateY(4px); }}
            to {{ opacity: 1; transform: translateY(0); }}
        }}
        .hx-skeleton-wrap {{
            display: flex;
            flex-direction: column;
            gap: 12px;
            min-height: 220px;
            padding: 16px;
            border-radius: 10px;
            border: 1px solid var(--hx-border);
            background: var(--hx-bg-card);
        }}
        .hx-skeleton-line {{
            height: 16px;
            border-radius: 6px;
            background: linear-gradient(
                90deg,
                var(--hx-skeleton-base) 25%,
                var(--hx-skeleton-shine) 50%,
                var(--hx-skeleton-base) 75%
            );
            background-size: 200% 100%;
            animation: hxShimmer 1.4s infinite linear;
        }}
        @keyframes hxShimmer {{
            0% {{ background-position: 200% 0; }}
            100% {{ background-position: -200% 0; }}
        }}
        @media (prefers-reduced-motion: reduce) {{
            .hx-fade-in, .hx-skeleton-line {{
                animation: none !important;
            }}
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_skeleton(container) -> None:
    """Render a layout-matched skeleton placeholder while waiting for LLM output."""
    container.markdown(
        """
        <div class="hx-skeleton-wrap" aria-busy="true" aria-label="Generating content">
            <div class="hx-skeleton-line" style="width: 45%;"></div>
            <div class="hx-skeleton-line" style="width: 92%;"></div>
            <div class="hx-skeleton-line" style="width: 88%;"></div>
            <div class="hx-skeleton-line" style="width: 76%;"></div>
            <div class="hx-skeleton-line" style="width: 95%;"></div>
            <div class="hx-skeleton-line" style="width: 60%;"></div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def init_session_state() -> None:
    """Initialize all Streamlit session state keys with defaults."""
    defaults = {
        "session_id": uuid.uuid4().hex[:12],
        "step": 0,
        "info": {},
        "questions": "",
        "solutions": "",
        "thinking_questions": "",
        "show_solutions": False,
        "show_thinking": False,
        "previous_session": None,
        "theme_mode": "Auto",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def reset_session() -> None:
    """Save current session snapshot for Undo, then reset state."""
    if st.session_state.step > 0 and st.session_state.info:
        st.session_state.previous_session = {
            "step": st.session_state.step,
            "info": dict(st.session_state.info),
            "questions": st.session_state.questions,
            "solutions": st.session_state.solutions,
            "thinking_questions": st.session_state.thinking_questions,
            "show_solutions": st.session_state.show_solutions,
            "show_thinking": st.session_state.show_thinking,
        }
    st.session_state.step = 0
    st.session_state.info = {}
    st.session_state.questions = ""
    st.session_state.solutions = ""
    st.session_state.thinking_questions = ""
    st.session_state.show_solutions = False
    st.session_state.show_thinking = False


def undo_reset() -> None:
    """Restore the most recently reset interview session."""
    snapshot = st.session_state.get("previous_session")
    if not snapshot:
        return
    for key, value in snapshot.items():
        st.session_state[key] = value
    st.session_state.previous_session = None


def build_markdown_export() -> str:
    """Format the generated interview pack as a downloadable Markdown document."""
    info = st.session_state.info
    lines = [
        "# HireX Technical Interview Pack",
        "",
        "## Candidate Profile",
        f"- **Name:** {info.get('name', 'N/A')}",
        f"- **Email:** {info.get('email', 'N/A')}",
        f"- **Phone:** {info.get('phone') or 'N/A'}",
        f"- **Experience:** {info.get('experience', 'N/A')} years",
        f"- **Desired Position:** {info.get('position') or 'N/A'}",
        f"- **Location:** {info.get('location') or 'N/A'}",
        f"- **Tech Stack:** {info.get('tech_stack', 'N/A')}",
        "",
        "## 5 Coding Interview Questions",
        st.session_state.questions or "_Not generated_",
    ]
    if st.session_state.show_solutions and st.session_state.solutions:
        lines.extend(["", "## Solutions", st.session_state.solutions])
    if st.session_state.show_thinking and st.session_state.thinking_questions:
        lines.extend(
            [
                "",
                "## 5 Open-Ended Thinking Questions",
                st.session_state.thinking_questions,
            ]
        )
    return "\n".join(lines) + "\n"


def validate_candidate_fields(
    name: str, email: str, phone: str, tech_stack: str
) -> dict[str, str]:
    """Validate candidate inputs and return a mapping of field_name -> error_message."""
    errors: dict[str, str] = {}
    if not name.strip():
        errors["name"] = "Full Name is required."
    if not email.strip():
        errors["email"] = "Email is required."
    elif not EMAIL_PATTERN.match(email.strip()):
        errors["email"] = "Enter a valid email address (e.g., alex@example.com)."
    if phone.strip() and not PHONE_PATTERN.match(phone.strip()):
        errors["phone"] = "Enter a valid phone number (digits, +, spaces, or hyphens)."
    if not tech_stack.strip():
        errors["tech_stack"] = "Tech Stack is required (e.g., Python, React, SQL)."
    return errors


def run_guarded_llm(
    prompt: str,
    *,
    api_key: str | None,
    model: str,
    cache_key: str | None,
    bypass_cache: bool,
) -> str:
    """Enforce rate limiting and execute the LLM call."""
    if is_rate_limit_enabled():
        rate_limiter.check_and_consume(st.session_state.session_id)
    return query_llm(
        prompt,
        api_key=api_key,
        model=model,
        cache_key=cache_key,
        bypass_cache=bypass_cache,
    )


init_session_state()

# Sidebar settings
with st.sidebar:
    st.header("⚙️ Settings")
    default_model = os.getenv("GROQ_MODEL", DEFAULT_MODEL)
    model_options = (
        AVAILABLE_MODELS
        if default_model in AVAILABLE_MODELS
        else [default_model, *AVAILABLE_MODELS]
    )
    selected_model = st.selectbox("Groq Model", options=model_options, index=0)

    theme_choice = st.selectbox(
        "Theme",
        options=["Auto", "Light", "Dark"],
        index=["Auto", "Light", "Dark"].index(st.session_state.theme_mode),
    )
    st.session_state.theme_mode = theme_choice

    bypass_cache = st.checkbox(
        "Generate fresh questions (bypass cache)",
        value=False,
        help="When unchecked, identical tech stack, role, and experience reuse cached results.",
    )

    env_key_present = bool(
        (os.getenv("GROQ_API_KEY") or os.getenv("APII") or "").strip()
    )
    api_key_override = st.text_input(
        "Groq API Key (optional override)",
        type="password",
        help="Overrides GROQ_API_KEY / APII from .env for this session.",
    )
    if env_key_present and not api_key_override:
        st.caption("✅ API key loaded from environment.")
    elif not env_key_present and not api_key_override:
        st.warning("No API key found in `.env`. Enter one above to generate questions.")

    st.divider()
    if st.button("🔄 Start New Interview", use_container_width=True):
        reset_session()
        st.toast("Session reset. You can undo below if needed.", icon="🔄")
        st.rerun()

    if st.session_state.previous_session is not None:
        if st.button("↩️ Undo Reset", use_container_width=True):
            undo_reset()
            st.toast("Previous interview session restored.", icon="↩️")
            st.rerun()

    metrics = latency_tracker.snapshot()
    if metrics["count"]:
        st.caption(
            f"📊 Latency: p50 {metrics['p50_ms']} ms · p95 {metrics['p95_ms']} ms"
        )

inject_custom_css(st.session_state.theme_mode)

st.title("👩‍💼 HireX: Smart Hiring Assistant")

# Step 0: Welcome (Empty / First-time State)
if st.session_state.step == 0:
    st.markdown('<div class="hx-fade-in">', unsafe_allow_html=True)
    st.write(get_intro_prompt())
    if st.button("🚀 Start", type="primary"):
        st.session_state.step = 1
        st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

# Step 1: Candidate Information Form
elif st.session_state.step == 1:
    st.markdown('<div class="hx-fade-in">', unsafe_allow_html=True)
    st.write(get_info_prompt())

    existing = st.session_state.info
    with st.form("info_form"):
        name = st.text_input("Full Name *", value=existing.get("name", ""))
        name_err_slot = st.empty()

        email = st.text_input("Email *", value=existing.get("email", ""))
        email_err_slot = st.empty()

        phone = st.text_input("Phone Number", value=existing.get("phone", ""))
        phone_err_slot = st.empty()

        experience = st.number_input(
            "Years of Experience *",
            min_value=0,
            max_value=50,
            value=int(existing.get("experience", 2)),
            step=1,
        )
        position = st.text_input(
            "Desired Position(s)", value=existing.get("position", "")
        )
        location = st.text_input("Current Location", value=existing.get("location", ""))
        tech_stack = st.text_area(
            "Your Tech Stack *",
            value=existing.get("tech_stack", ""),
            placeholder="e.g., Python, FastAPI, PostgreSQL, Docker, React",
        )
        stack_err_slot = st.empty()

        submitted = st.form_submit_button(
            "Generate Interview Questions", type="primary"
        )

    if submitted:
        field_errors = validate_candidate_fields(name, email, phone, tech_stack)
        if field_errors:
            if "name" in field_errors:
                name_err_slot.error(field_errors["name"])
            if "email" in field_errors:
                email_err_slot.error(field_errors["email"])
            if "phone" in field_errors:
                phone_err_slot.error(field_errors["phone"])
            if "tech_stack" in field_errors:
                stack_err_slot.error(field_errors["tech_stack"])
        else:
            st.session_state.info = {
                "name": name.strip(),
                "email": email.strip(),
                "phone": phone.strip(),
                "experience": experience,
                "position": position.strip(),
                "location": location.strip(),
                "tech_stack": tech_stack.strip(),
            }
            question_prompt = generate_question_only_prompt(
                st.session_state.info["tech_stack"],
                st.session_state.info["experience"],
                st.session_state.info["position"],
            )
            q_cache_key = response_cache.make_key(
                "questions",
                selected_model,
                st.session_state.info["tech_stack"].lower(),
                str(st.session_state.info["experience"]),
                st.session_state.info["position"].lower(),
            )
            skeleton_slot = st.empty()
            render_skeleton(skeleton_slot)
            try:
                st.session_state.questions = run_guarded_llm(
                    question_prompt,
                    api_key=api_key_override or None,
                    model=selected_model,
                    cache_key=q_cache_key,
                    bypass_cache=bypass_cache,
                )
                skeleton_slot.empty()
                st.session_state.solutions = ""
                st.session_state.thinking_questions = ""
                st.session_state.show_solutions = False
                st.session_state.show_thinking = False
                st.session_state.step = 2
                st.toast("5 coding interview questions generated!", icon="✅")
                st.rerun()
            except (LLMError, RateLimitExceeded) as exc:
                skeleton_slot.empty()
                st.error(f"⚠️ {exc}")
                st.toast("Failed to generate questions.", icon="⚠️")
    st.markdown("</div>", unsafe_allow_html=True)

# Step 2: Questions, Solutions & Thinking Questions
elif st.session_state.step == 2:
    st.markdown('<div class="hx-fade-in">', unsafe_allow_html=True)
    info = st.session_state.info
    with st.expander("👤 Candidate Profile", expanded=False):
        st.markdown(
            f"**Name:** {info.get('name')} | "
            f"**Experience:** {info.get('experience')} yrs | "
            f"**Position:** {info.get('position') or 'Not specified'}\n\n"
            f"**Tech Stack:** {info.get('tech_stack')}"
        )

    st.subheader("📝 5 Coding Interview Questions")
    st.markdown(st.session_state.questions)

    col1, col2 = st.columns(2)
    with col1:
        if not st.session_state.show_solutions:
            if st.button("🔍 Show Solutions", use_container_width=True):
                solution_prompt = generate_solution_only_prompt(
                    info["tech_stack"],
                    info["experience"],
                    st.session_state.questions,
                    info.get("position", ""),
                )
                sol_cache_key = response_cache.make_key(
                    "solutions",
                    selected_model,
                    info["tech_stack"].lower(),
                    str(info["experience"]),
                    st.session_state.questions,
                )
                skeleton_slot = st.empty()
                render_skeleton(skeleton_slot)
                try:
                    st.session_state.solutions = run_guarded_llm(
                        solution_prompt,
                        api_key=api_key_override or None,
                        model=selected_model,
                        cache_key=sol_cache_key,
                        bypass_cache=bypass_cache,
                    )
                    skeleton_slot.empty()
                    st.session_state.show_solutions = True
                    st.toast("Solutions ready!", icon="✅")
                    st.rerun()
                except (LLMError, RateLimitExceeded) as exc:
                    skeleton_slot.empty()
                    st.error(f"⚠️ {exc}")

    with col2:
        if is_thinking_questions_enabled() and not st.session_state.show_thinking:
            if st.button("💡 Generate Thinking Questions", use_container_width=True):
                thinking_prompt = generate_thinking_prompt(
                    info["tech_stack"],
                    info["experience"],
                    info.get("position", ""),
                )
                think_cache_key = response_cache.make_key(
                    "thinking",
                    selected_model,
                    info["tech_stack"].lower(),
                    str(info["experience"]),
                    info.get("position", "").lower(),
                )
                skeleton_slot = st.empty()
                render_skeleton(skeleton_slot)
                try:
                    st.session_state.thinking_questions = run_guarded_llm(
                        thinking_prompt,
                        api_key=api_key_override or None,
                        model=selected_model,
                        cache_key=think_cache_key,
                        bypass_cache=bypass_cache,
                    )
                    skeleton_slot.empty()
                    st.session_state.show_thinking = True
                    st.toast("Thinking questions generated!", icon="💡")
                    st.rerun()
                except (LLMError, RateLimitExceeded) as exc:
                    skeleton_slot.empty()
                    st.error(f"⚠️ {exc}")

    if st.session_state.show_solutions:
        st.divider()
        st.subheader("✅ Solutions")
        st.markdown(st.session_state.solutions)

    if st.session_state.show_thinking:
        st.divider()
        st.subheader("💭 5 Open-Ended Thinking Questions")
        st.markdown(st.session_state.thinking_questions)

    st.divider()
    action_col1, action_col2 = st.columns(2)
    with action_col1:
        if is_markdown_export_enabled():
            st.download_button(
                label="📥 Download Interview Pack (.md)",
                data=build_markdown_export(),
                file_name="hirex_interview_pack.md",
                mime="text/markdown",
                use_container_width=True,
            )
    with action_col2:
        if st.button("✅ End Session", type="primary", use_container_width=True):
            st.session_state.step = 3
            st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

# Step 3: Completion
elif st.session_state.step == 3:
    st.markdown('<div class="hx-fade-in">', unsafe_allow_html=True)
    st.success("🎉 Thank you for using HireX! Your interview pack is ready.")
    col1, col2 = st.columns(2)
    with col1:
        if is_markdown_export_enabled():
            st.download_button(
                label="📥 Download Interview Pack (.md)",
                data=build_markdown_export(),
                file_name="hirex_interview_pack.md",
                mime="text/markdown",
                use_container_width=True,
            )
    with col2:
        if st.button(
            "🔄 Start New Interview", type="primary", use_container_width=True
        ):
            reset_session()
            st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)
