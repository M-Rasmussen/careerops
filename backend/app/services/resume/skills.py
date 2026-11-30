"""Locally maintained skill dictionary for resume import. Add entries freely: canonical name -> category and aliases.

Matching is whole-token and longest-first, so "Java" never matches inside "JavaScript" and "SQL" never inside
"PostgreSQL". Entries marked AMBIGUOUS are ordinary words or single letters ("Go", "R", "C"); they are only recognised
as an exact item in a skills list, never in running text."""

import re

LANG, FW, DB, CLOUD, DEVOPS, TEST, DATA, TOOLS = (
    "Programming Languages", "Frameworks and Libraries", "Databases", "Cloud and Infrastructure", "DevOps", "Testing",
    "Data and Analytics", "Tools",
)

# canonical: (category, extra aliases)
SKILLS: dict[str, tuple[str, tuple[str, ...]]] = {
    "Python": (LANG, ()), "Java": (LANG, ()), "JavaScript": (LANG, ("JS", "ECMAScript")), "TypeScript": (LANG, ("TS",)),
    "C++": (LANG, ("CPP",)), "C#": (LANG, ("C Sharp", "CSharp")), "Kotlin": (LANG, ()), "Scala": (LANG, ()),
    "Ruby": (LANG, ()), "PHP": (LANG, ()), "Perl": (LANG, ()), "Elixir": (LANG, ()), "Haskell": (LANG, ()),
    "Bash": (LANG, ("Shell scripting",)), "PowerShell": (LANG, ()), "SQL": (LANG, ()), "HTML": (LANG, ("HTML5",)),
    "CSS": (LANG, ("CSS3",)), "MATLAB": (LANG, ()), "Objective-C": (LANG, ()), "Dart": (LANG, ()), "Lua": (LANG, ()),
    "Rust": (LANG, ()), "Swift": (LANG, ()), "Go": (LANG, ("Golang",)), "R": (LANG, ()), "C": (LANG, ()),
    "React": (FW, ("React.js", "ReactJS")), "React Native": (FW, ()), "Angular": (FW, ("AngularJS",)),
    "Vue.js": (FW, ("Vue", "VueJS")), "Svelte": (FW, ()), "Next.js": (FW, ("NextJS",)), "Node.js": (FW, ("Node", "NodeJS")),
    "Express": (FW, ("Express.js", "ExpressJS")), "Django": (FW, ()), "Flask": (FW, ()), "FastAPI": (FW, ()),
    "Spring": (FW, ()), "Spring Boot": (FW, ()), "Ruby on Rails": (FW, ("Rails",)), ".NET": (FW, ("dotnet",)),
    "ASP.NET": (FW, ()), "Laravel": (FW, ()), "jQuery": (FW, ()), "Redux": (FW, ()), "Tailwind CSS": (FW, ("Tailwind",)),
    "Bootstrap": (FW, ()), "GraphQL": (FW, ()), "SQLAlchemy": (FW, ()), "Pydantic": (FW, ()), "Celery": (FW, ()),
    "pandas": (DATA, ()), "NumPy": (DATA, ()), "scikit-learn": (DATA, ("sklearn",)), "TensorFlow": (DATA, ()),
    "PyTorch": (DATA, ()), "Spark": (DATA, ("Apache Spark", "PySpark")), "Airflow": (DATA, ("Apache Airflow",)),
    "Tableau": (DATA, ()), "Power BI": (DATA, ("PowerBI",)), "Excel": (DATA, ("Microsoft Excel",)),
    "PostgreSQL": (DB, ("Postgres",)), "MySQL": (DB, ()), "SQLite": (DB, ()), "SQL Server": (DB, ("MSSQL", "Microsoft SQL Server")),
    "Oracle Database": (DB, ()), "MongoDB": (DB, ("Mongo",)), "Redis": (DB, ()), "Elasticsearch": (DB, ()),
    "DynamoDB": (DB, ()), "Cassandra": (DB, ()), "Snowflake": (DB, ()), "BigQuery": (DB, ()),
    "AWS": (CLOUD, ("Amazon Web Services",)), "Azure": (CLOUD, ("Microsoft Azure",)), "Google Cloud": (CLOUD, ("GCP", "Google Cloud Platform")),
    "Heroku": (CLOUD, ()), "Linux": (CLOUD, ()), "Nginx": (CLOUD, ()), "Terraform": (CLOUD, ()), "Kubernetes": (CLOUD, ("K8s",)),
    "Docker": (DEVOPS, ()), "Git": (DEVOPS, ()), "GitHub Actions": (DEVOPS, ()), "GitLab CI": (DEVOPS, ()),
    "Jenkins": (DEVOPS, ()), "Ansible": (DEVOPS, ()), "CI/CD": (DEVOPS, ()), "Prometheus": (DEVOPS, ()), "Grafana": (DEVOPS, ()),
    "pytest": (TEST, ()), "Jest": (TEST, ()), "Vitest": (TEST, ()), "Cypress": (TEST, ()), "Playwright": (TEST, ()),
    "Selenium": (TEST, ()), "JUnit": (TEST, ()),
    "Jira": (TOOLS, ()), "Figma": (TOOLS, ()), "Postman": (TOOLS, ()), "REST APIs": (TOOLS, ("REST", "RESTful APIs")),
}

# Plain words or single letters: only an exact skills-list item counts, matched case-sensitively.
AMBIGUOUS = {"Go", "R", "C", "Swift", "Rust", "Spring", "Express", "Node", "Rails", "Excel", "Vue", "Mongo", "REST",
             "JS", "TS", "Tailwind", "Spark", "Airflow", "Snowflake", "Cassandra", "Redux", "Bootstrap", "Jest",
             "Grafana", "Jira", "Postman", "Celery", "Flask", "Dart", "Lua", "Ruby", "Perl", "Oracle Database"}

ALIASES: dict[str, str] = {}
for _name, (_cat, _aliases) in SKILLS.items():
    for _alias in (_name, *_aliases):
        ALIASES[_alias.lower()] = _name


def lookup(item: str) -> str | None:
    """Canonical skill for one exact skills-list item ("python", "Node.js"), or None."""
    text = item.strip()
    name = ALIASES.get(text.lower())
    if name and len(text) <= 2 and text not in (name, *SKILLS[name][1]):
        return None  # "r", "c", "go": only as conventionally written
    return name


def category(name: str) -> str:
    return SKILLS[name][0]


_EDGE_BEFORE = r"(?<![A-Za-z0-9+#.])"  # longest alias first, so "React Native" wins over "React"
_EDGE_AFTER = r"(?![A-Za-z0-9+#])"
_PROSE = re.compile(
    _EDGE_BEFORE + "(" + "|".join(re.escape(a) for a in sorted(
        (alias for alias, name in ALIASES.items() if name not in AMBIGUOUS and alias not in {x.lower() for x in AMBIGUOUS}),
        key=len, reverse=True)) + ")" + _EDGE_AFTER,
    re.IGNORECASE,
)


def find_in_text(text: str) -> list[str]:
    """Unambiguous skills mentioned anywhere in running text, in order of first mention."""
    found: list[str] = []
    for m in _PROSE.finditer(text):
        name = ALIASES[m.group(1).lower()]
        if name not in found:
            found.append(name)
    return found
