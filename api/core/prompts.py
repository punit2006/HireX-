"""Prompt templates for HireX interview question generation."""

from __future__ import annotations


def get_intro_prompt() -> str:
    """Return the welcome message shown on the landing step."""
    return (
        "👋 Welcome to **HireX** – your smart AI Hiring Assistant!\n\n"
        "We generate technical coding and open-ended interview questions "
        "tailored to a candidate's skills, role, and experience level.\n\n"
        "Click **Start** below to enter candidate details."
    )


def get_info_prompt() -> str:
    """Return instructions for the candidate details form."""
    return (
        "Please fill out the following details to customize the interview questions:\n"
        "- **Full Name**, **Email**, **Years of Experience**, and **Tech Stack** are required.\n"
        "- **Desired Position(s)**, **Phone Number**, and **Current Location** help add context."
    )


def generate_question_only_prompt(
    tech_stack: str, experience: str | int | float, position: str = ""
) -> str:
    """Build the prompt to generate 5 technical coding interview questions."""
    role_context = f" targeting a **{position}** role" if position.strip() else ""
    return f"""You are a senior technical interviewer.

Generate 5 **technical coding interview questions only** (no answers) for a candidate
with {experience} years of experience{role_context} in the following tech stack:

{tech_stack}

The questions should test practical coding ability — logic, implementation, algorithms,
data structures, or system design — tailored to the listed technologies and experience.

Respond only in this numbered format:
1. **Question:** ...
2. **Question:** ...
3. **Question:** ...
4. **Question:** ...
5. **Question:** ...
"""


def generate_solution_only_prompt(
    tech_stack: str,
    experience: str | int | float,
    questions: str,
    position: str = "",
) -> str:
    """Build the prompt to generate code solutions and explanations for the 5 questions."""
    role_context = f" targeting a **{position}** role" if position.strip() else ""
    return f"""You are an expert AI coding interview assistant.

Provide detailed solutions to the following 5 coding interview questions for a candidate
with {experience} years of experience{role_context} in:

Tech Stack: {tech_stack}

Each answer must include:
- Complete, clean, executable code using the relevant language/technology from the tech stack
- Brief explanation of the approach, time/space complexity (where relevant), and why it works

Questions:
{questions}

Respond in this numbered format:
1. **Answer:**
```
# code here
```
**Explanation:** ...

2. **Answer:** ...
3. **Answer:** ...
4. **Answer:** ...
5. **Answer:** ...
"""


def generate_thinking_prompt(
    tech_stack: str, experience: str | int | float, position: str = ""
) -> str:
    """Build the prompt to generate 5 open-ended architectural/thinking questions."""
    role_context = f" for a **{position}** role" if position.strip() else ""
    return f"""You are a principal engineer conducting a technical discussion.

Generate 5 advanced, open-ended "thinking" interview questions{role_context}
for a candidate with {experience} years of experience in {tech_stack}.
Focus on architecture, trade-offs, debugging, scalability, and real-world engineering judgment.
Return numbered questions only, without answers.
"""
