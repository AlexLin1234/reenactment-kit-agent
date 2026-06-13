"""
Resume screening agent using the OpenAI Agents SDK.

Reads every resume in the resumes/ folder, scores each candidate against a
job description, flags top candidates (score >= 70), and generates tailored
interview questions based on each candidate's specific background.

Supports PDF (text-layer) and .txt resumes. For scanned PDFs, OCR the file
first — see the qa_manual_agent for an example OCR pipeline.

Usage:
    # Screen using a job description file:
    uv run --with python-dotenv --with pymupdf python -m examples.resume_screener.main --jd job.txt

    # Paste the job description interactively:
    uv run --with python-dotenv --with pymupdf python -m examples.resume_screener.main
"""

import argparse
import asyncio
import pathlib
import sys
from typing import Annotated, Literal

try:
    from dotenv import load_dotenv
    load_dotenv(pathlib.Path(__file__).parent / ".env")
except ImportError:
    pass

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from pydantic import BaseModel, Field

from agents import Agent, Runner, function_tool

RESUMES_DIR = pathlib.Path(__file__).parent / "resumes"

# ---------------------------------------------------------------------------
# Resume reading
# ---------------------------------------------------------------------------

def _read_pdf(path: pathlib.Path) -> str:
    # Try pymupdf first (fastest, handles most PDFs)
    try:
        import fitz
        doc = fitz.open(str(path))
        pages = []
        for i, page in enumerate(doc, 1):
            text = page.get_text().strip()
            if text:
                pages.append(f"[Page {i}]\n{text}")
        result = "\n\n".join(pages)
        if result.strip():
            return result
    except Exception:
        pass  # fall through to pypdf

    # Fallback: pypdf handles compression variants that MuPDF cannot
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        pages = []
        for i, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or "").strip()
            if text:
                pages.append(f"[Page {i}]\n{text}")
        result = "\n\n".join(pages)
        if result.strip():
            return result
    except ImportError:
        return "[PDF reading requires pymupdf or pypdf: uv run --with pymupdf --with pypdf ...]"
    except Exception:
        pass

    return "[No text could be extracted — PDF may be scanned or use an unsupported encoding]"


def _read_file(path: pathlib.Path) -> str:
    if path.suffix.lower() == ".pdf":
        return _read_pdf(path)
    return path.read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Structured output
# ---------------------------------------------------------------------------

class InterviewQuestion(BaseModel):
    question: str
    category: Literal["technical", "behavioral", "situational", "background"]
    rationale: str = Field(description="Why this question for this specific candidate")


class CandidateEvaluation(BaseModel):
    candidate_name: str = Field(
        description="Full name from the resume, or the filename if not found"
    )
    filename: str
    overall_score: int = Field(ge=0, le=100, description="Overall fit 0-100")
    skill_match_score: int = Field(ge=0, le=100, description="Required skills coverage")
    experience_score: int = Field(ge=0, le=100, description="Years and relevance of experience")
    education_score: int = Field(ge=0, le=100, description="Education fit")
    key_strengths: list[str] = Field(description="3-5 concrete strengths relevant to the role")
    skill_gaps: list[str] = Field(description="Missing or weak areas vs the job requirements")
    is_top_candidate: bool = Field(description="True when overall_score >= 70")
    summary: str = Field(description="2-3 sentence evaluation suitable for a hiring manager")
    interview_questions: list[InterviewQuestion] = Field(
        description=(
            "Tailored questions based on this candidate's background. "
            "5-7 questions for top candidates, 2-3 for others. "
            "Questions should probe their specific experience, fill known gaps, "
            "or explore standout claims on their resume."
        )
    )


class ScreeningReport(BaseModel):
    job_title: str
    total_candidates: int
    top_candidates: list[str] = Field(
        description="Names of flagged candidates sorted by score descending"
    )
    evaluations: list[CandidateEvaluation] = Field(
        description="All candidates sorted by overall_score descending"
    )


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@function_tool
def list_resumes() -> str:
    """List all resume files available in the resumes folder."""
    supported = {".pdf", ".txt", ".md"}
    files = sorted(f for f in RESUMES_DIR.iterdir() if f.suffix.lower() in supported)
    if not files:
        return f"No resumes found in {RESUMES_DIR}. Add .pdf or .txt files and re-run."
    return "\n".join(f.name for f in files)


@function_tool
def read_resume(
    filename: Annotated[str, "Resume filename to read, e.g. 'jane_doe.pdf'"],
) -> str:
    """Read and return the full text of a resume. Call this for every candidate."""
    path = RESUMES_DIR / filename
    if not path.exists():
        return f"File not found: {filename}"
    content = _read_file(path)
    return f"=== {filename} ===\n\n{content}"


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------

def build_agent(job_description: str) -> Agent:
    return Agent(
        name="Resume Screener",
        instructions=(
            "You are a senior technical recruiter and hiring manager.\n\n"
            "JOB DESCRIPTION:\n"
            f"{job_description}\n\n"
            "YOUR TASK:\n"
            "1. Call list_resumes() to see every available candidate.\n"
            "2. Call read_resume(filename) for each one — read ALL of them before scoring.\n"
            "3. Score every candidate on overall fit (0-100), skill match, experience, "
            "and education — be rigorous and consistent across candidates.\n"
            "4. Flag candidates with overall_score >= 70 as top candidates.\n"
            "5. Generate interview questions tailored to each individual:\n"
            "   - Top candidates: 5-7 questions that probe their strongest claims, "
            "explore any gaps, and assess culture/team fit.\n"
            "   - Other candidates: 2-3 questions focused on their biggest gaps.\n"
            "   Questions must reference specifics from their resume "
            "(e.g. their company, project, or technology).\n"
            "6. Return a complete ScreeningReport with evaluations sorted by score."
        ),
        tools=[list_resumes, read_resume],
        output_type=ScreeningReport,
    )


# ---------------------------------------------------------------------------
# Report display
# ---------------------------------------------------------------------------

_BAR = 28


def _score_bar(score: int) -> str:
    filled = round(score / 100 * _BAR)
    return "[" + "#" * filled + "-" * (_BAR - filled) + f"] {score:3}/100"


def _print_report(report: ScreeningReport) -> None:
    sep = "=" * 66

    print(f"\n{sep}")
    print(f"  SCREENING REPORT  --  {report.job_title}")
    print(f"  {report.total_candidates} candidates evaluated  |  "
          f"{len(report.top_candidates)} top candidates flagged")
    print(sep)

    if report.top_candidates:
        print("\n  *** TOP CANDIDATES ***")
        for i, name in enumerate(report.top_candidates, 1):
            print(f"  {i}. {name}")

    for ev in report.evaluations:
        print(f"\n{sep}")
        flag = "  *** TOP CANDIDATE ***" if ev.is_top_candidate else ""
        print(f"  {ev.candidate_name}  ({ev.filename}){flag}")
        print(sep)

        print(f"  Overall      {_score_bar(ev.overall_score)}")
        print(f"  Skills       {_score_bar(ev.skill_match_score)}")
        print(f"  Experience   {_score_bar(ev.experience_score)}")
        print(f"  Education    {_score_bar(ev.education_score)}")

        print(f"\n  {ev.summary}")

        if ev.key_strengths:
            print("\n  Strengths:")
            for s in ev.key_strengths:
                print(f"    + {s}")

        if ev.skill_gaps:
            print("\n  Gaps:")
            for g in ev.skill_gaps:
                print(f"    - {g}")

        if ev.interview_questions:
            print("\n  Interview Questions:")
            for i, q in enumerate(ev.interview_questions, 1):
                print(f"\n    {i}. [{q.category.upper()}]")
                print(f"       {q.question}")
                print(f"       Why: {q.rationale}")

    print(f"\n{sep}\n")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main() -> None:
    parser = argparse.ArgumentParser(description="Screen resumes against a job description.")
    parser.add_argument(
        "--jd",
        type=pathlib.Path,
        default=None,
        help="Path to a job description .txt file.",
    )
    args = parser.parse_args()

    if args.jd:
        if not args.jd.exists():
            print(f"Error: job description file not found: {args.jd}")
            return
        job_description = args.jd.read_text(encoding="utf-8")
    else:
        print("Paste the job description, then press Enter twice + Ctrl+Z (Windows) or Ctrl+D (Mac/Linux):\n")
        lines: list[str] = []
        try:
            while True:
                lines.append(input())
        except EOFError:
            pass
        job_description = "\n".join(lines).strip()

    if not job_description:
        print("Error: no job description provided.")
        return

    if not RESUMES_DIR.exists():
        RESUMES_DIR.mkdir()

    resume_files = [
        f for f in RESUMES_DIR.iterdir()
        if f.suffix.lower() in {".pdf", ".txt", ".md"}
    ]
    if not resume_files:
        print(f"No resumes found in {RESUMES_DIR}/")
        print("Add .pdf or .txt resume files there and re-run.")
        return

    print(f"\n[screener] Found {len(resume_files)} resume(s). Starting screening...\n")

    agent = build_agent(job_description)
    result = await Runner.run(
        agent,
        input="Screen all available resumes against the job description and return a full ScreeningReport.",
    )

    report: ScreeningReport = result.final_output
    _print_report(report)


if __name__ == "__main__":
    asyncio.run(main())
