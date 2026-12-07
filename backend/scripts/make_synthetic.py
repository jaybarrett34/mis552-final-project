"""Regenerate the synthetic corpus in content/synthetic/ (deterministic: same seed, same files).

    uv run python scripts/make_synthetic.py

jobs.json      48 postings from fictional employers, with real requirement lists so matching/ranking work
students.json  4 synthetic students (resume text + target profile) for demo accounts and the admin panel
All names, companies and contact details are invented (example.edu, 555-01xx numbers), so redaction is visible."""

from __future__ import annotations

import json
import random
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "content" / "synthetic"
rng = random.Random(552)

COMPANIES = ["Saguaro Analytics", "Mesa Ridge Health", "Copperline Logistics", "Bluebonnet Bank", "Riverbend Robotics",
             "Lumen Grove Media", "Cactus Cloud", "Northwind Clinics", "Pinecrest Insurance", "Helio Grid Energy",
             "Tangent Retail", "Quillstone Education", "Harbor & Vale Consulting", "Redrock Games", "Sonora Biotech",
             "Juniper Civic Labs"]
CITIES = ["Tucson, AZ", "Phoenix, AZ", "Denver, CO", "Austin, TX", "Seattle, WA", "Chicago, IL", "New York, NY",
          "Boston, MA", "San Diego, CA", "Salt Lake City, UT"]

ROLES = {
    "Data Analyst": (["SQL", "Excel", "Tableau", "statistics", "Python"], ["dbt", "A/B testing", "Looker"],
                     "clean and analyze operational data, build dashboards, and present findings to stakeholders"),
    "Product Analyst": (["SQL", "product metrics", "experimentation", "Excel"], ["Amplitude", "Python", "A/B testing"],
                        "define product metrics, size opportunities, and partner with product managers on experiments"),
    "Software Engineer": (["Python", "Git", "REST APIs", "data structures"], ["TypeScript", "AWS", "Docker"],
                          "build and test backend services, review code, and ship features with a small team"),
    "Machine Learning Engineer": (["Python", "PyTorch", "machine learning", "SQL"], ["MLOps", "LLMs", "Docker"],
                                  "train, evaluate and deploy models, and monitor them in production"),
    "UX Researcher": (["user interviews", "usability testing", "survey design"], ["Figma", "statistics", "Dovetail"],
                      "plan and run research studies and turn findings into design recommendations"),
    "Business Analyst": (["Excel", "requirements gathering", "SQL", "process mapping"], ["Power BI", "Jira", "Visio"],
                         "gather requirements, map processes, and report on KPIs for operations leaders"),
    "Marketing Analyst": (["Excel", "Google Analytics", "SQL", "campaign reporting"], ["Python", "HubSpot", "A/B testing"],
                          "measure campaign performance and recommend budget shifts across channels"),
    "Data Engineer": (["SQL", "Python", "ETL", "data modeling"], ["Airflow", "Spark", "Snowflake"],
                      "build reliable pipelines and data models that analysts and models depend on"),
}
LEVELS = [("Intern", "Internship"), ("Associate", "Full-time"), ("Junior", "Full-time"), ("", "Full-time"),
          ("New Grad", "Full-time"), ("Co-op", "Internship")]
MODES = ["On-site", "Hybrid", "Remote"]


def job(i: int) -> dict:
    role = list(ROLES)[i % len(ROLES)]
    req, pref, duty = ROLES[role]
    lvl, jtype = LEVELS[(i // len(ROLES)) % len(LEVELS)]
    title = f"{lvl} {role}".strip() if lvl not in ("Intern", "Co-op") else f"{role} {lvl}"
    company, city, mode = rng.choice(COMPANIES), rng.choice(CITIES), MODES[i % 3]
    team = rng.choice(["growth", "operations", "platform", "clinical", "risk", "customer", "research"])
    desc = (f"{company} is hiring a {title} for the {team} team ({mode.lower()}, {city}). You will {duty}. "
            f"Required: {', '.join(req)}. Preferred: {', '.join(pref)}. "
            f"{'This is a 12-week paid internship for students graduating 2027-2028.' if jtype == 'Internship' else 'Open to new graduates; 0-2 years of experience.'} "
            "Synthetic posting for the VFJ course demo.")
    return {"id": f"s{i + 1:03d}", "title": title, "company": company, "loc": "Remote (US)" if mode == "Remote" else city,
            "type": jtype, "mode": mode, "tags": req[:3], "description": desc, "days_ago": rng.randint(0, 20), "url": ""}


STUDENTS = [
    {"username": "maya", "tier": "pro", "role_family": "data analyst", "resume": """Maya Torres
maya.torres@example.edu | (520) 555-0142 | linkedin.com/in/maya-torres-demo
B.S. Statistics, University of Arizona, 2027
EXPERIENCE
Data Intern, Tucson Water District, Summer 2026
• Built a SQL + Tableau dashboard tracking 40 pump stations, used weekly by 6 supervisors.
• Cleaned 3 years of meter data in Python, cutting report prep from 2 days to 3 hours.
PROJECTS
• A/B test analysis of a campus newsletter (n=2,100); presented results to student government.
SKILLS
SQL, Python, Excel, Tableau, statistics, R"""},
    {"username": "dev", "tier": "pro", "role_family": "software engineer", "resume": """Devin Okafor
B.S. Computer Science, Arizona State University, 2027
EXPERIENCE
Software Engineering Intern, Copperline Logistics (synthetic), Summer 2026
• Built a REST API in Python/FastAPI for shipment tracking serving 15k requests/day.
• Added CI tests with pytest, raising coverage from 41% to 78%.
PROJECTS
• Discord bot in TypeScript used by 300 students for study-group matching.
SKILLS
Python, TypeScript, Git, Docker, SQL, AWS"""},
    {"username": "lena", "tier": "free", "role_family": "ux research intern", "resume": """Lena Park
B.A. Psychology, minor in Information Science, 2028
EXPERIENCE
Research Assistant, Cognition Lab, 2025-2026
• Ran 24 moderated usability sessions for a campus app redesign.
• Designed and fielded a 30-question survey (n=410); summarized findings for the PI.
• Coded interview transcripts in Dovetail and presented three themes to the lab.
ACTIVITIES
Peer mentor, Psychology Student Association (2024-present)
SKILLS
user interviews, survey design, Figma, SPSS, Excel"""},
    {"username": "sam", "tier": "free", "role_family": "business analyst", "resume": """Sam Rivera
B.S. Business Administration (MIS), 2027
EXPERIENCE
Operations Assistant, Campus Rec, 2025-2026
• Helped with scheduling for staff and the front desk.
• Responsible for Excel reports.
• Worked on the equipment checkout process.
ACTIVITIES
Member, Business Club; volunteer at the campus food pantry
SKILLS
Excel, PowerPoint, Word, customer service"""},
]

if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "jobs.json").write_text(json.dumps([job(i) for i in range(48)], indent=1) + "\n")
    (OUT / "students.json").write_text(json.dumps(STUDENTS, indent=1) + "\n")
    print(f"wrote {OUT}/jobs.json (48) and students.json ({len(STUDENTS)})")
