"""The one technology vocabulary, shared by job cards (job_insights.technologies) and resume import (resume.skills).

Each entry has a canonical name, the profile category it defaults to, its aliases, and `job`, the rule for job
descriptions: None = not shown on job cards; True = the canonical name or any alias; a regex = a context rule (for
example "Go" only next to punctuation). Job cards list technologies in the order of this tuple. Each consumer keeps its
own matching policy; neither keeps its own list of names.

Where the two old lists named a technology differently, the resume name won (official product names, already stored
in applicant profiles; job-card technologies are computed per request): "Google Cloud" (was "GCP" on job cards),
"Vue.js" (was "Vue"), "Ruby on Rails" (was "Rails"), and "Spring Boot" for postings that say Spring Boot (was "Spring";
"Spring" now means the Spring Framework).
"""

from typing import NamedTuple

LANG, FW, DB, CLOUD, DEVOPS, TEST, DATA, TOOLS = (
    "Programming Languages", "Frameworks and Libraries", "Databases", "Cloud and Infrastructure", "DevOps", "Testing",
    "Data and Analytics", "Tools",
)


class Tech(NamedTuple):
    name: str
    category: str
    aliases: tuple[str, ...] = ()
    job: bool | str | None = None


T = Tech
VOCABULARY: tuple[Tech, ...] = (
    # Recognised in job descriptions (case-insensitive, whole words). Explicit rules where an alias or plain word
    # would cause false matches: "Java" not in "Java Script", "Go"/"Rust"/"Swift"/"Flask"/"Spark" only capitalised.
    T("Python", LANG, job=True),
    T("Java", LANG, ("Java 8", "Java 11", "Java 17", "Java 21"), job=r"java(?!\s*script)"),
    T("JavaScript", LANG, ("JS", "ECMAScript"), job="javascript"),
    T("TypeScript", LANG, ("TS",), job="typescript"),
    T("Go", LANG, ("Golang",), job=r"golang|(?<=[,/(] )(?-i:Go)|(?<=[,/(])(?-i:Go)|(?-i:Go)(?=\s*[,/)])"),
    T("C#", LANG, ("C Sharp", "CSharp"), job="c#"),
    T("C++", LANG, ("CPP",), job=r"c\+\+"),
    T(".NET", FW, ("dotnet",), job=r"\.net(?:\s*core)?"),
    T("Ruby", LANG, job=True),
    T("Ruby on Rails", FW, ("Rails",), job=r"ruby on rails|(?-i:Rails)"),
    T("PHP", LANG, job=True),
    T("Kotlin", LANG, job=True),
    T("Scala", LANG, job=True),
    T("Rust", LANG, job="(?-i:Rust)"),
    T("Swift", LANG, job="(?-i:Swift)"),
    T("SQL", LANG, job=True),
    T("PostgreSQL", DB, ("Postgres",), job=True),
    T("MySQL", DB, job=True),
    T("MongoDB", DB, ("Mongo",), job=True),
    T("Redis", DB, job=True),
    T("Kafka", DATA, job=True),
    T("Spark", DATA, ("Apache Spark", "PySpark"), job="apache spark|(?-i:Spark)"),
    T("Airflow", DATA, ("Apache Airflow",), job=True),
    T("Snowflake", DB, job=True),
    T("AWS", CLOUD, ("Amazon Web Services",), job=True),
    T("Azure", CLOUD, ("Microsoft Azure",), job=True),
    T("Google Cloud", CLOUD, ("GCP", "Google Cloud Platform"), job=True),
    T("Docker", DEVOPS, job=True),
    T("Kubernetes", CLOUD, ("K8s",), job=True),
    T("OpenShift", CLOUD, ("Red Hat OpenShift", "OpenShift Container Platform"), job=True),
    T("Terraform", CLOUD, job=True),
    T("Ansible", DEVOPS, job=True),
    T("Jenkins", DEVOPS, job=True),
    T("GitHub Actions", DEVOPS, job=True),
    T("GitLab CI", DEVOPS, job=True),
    T("Linux", CLOUD, job=True),
    T("Bash", LANG, ("Shell scripting",), job="bash"),
    T("React", FW, ("React.js", "ReactJS"), job=True),
    T("Angular", FW, ("AngularJS",), job="angular"),
    T("Vue.js", FW, ("Vue", "VueJS"), job=r"vue(?:\.js)?"),
    T("Node.js", FW, ("Node", "NodeJS"), job=r"node(?:\.js|js)"),
    T("Django", FW, job=True),
    T("Flask", FW, job="(?-i:Flask)"),
    T("FastAPI", FW, job=True),
    T("Spring Boot", FW, job=r"spring\s*boot"),
    T("Spring", FW, job=r"spring\s*framework"),
    T("GraphQL", FW, job=True),
    T("REST APIs", TOOLS, ("REST", "RESTful APIs", "REST API", "RESTful API"), job=r"rest(?:ful)?\s+apis?"),
    T("gRPC", FW, job=True),
    T("Microservices", CLOUD, job="micro-?services"),
    T("Selenium", TEST, ("Selenium WebDriver", "WebDriver"), job=True),
    T("TestNG", TEST, job=True),
    T("Cucumber", TEST, ("Cucumber BDD",), job=True),
    T("REST Assured", TEST, ("RestAssured", "Rest-Assured"), job=True),
    T("Cypress", TEST, job=True),
    T("Playwright", TEST, job=True),
    T("pytest", TEST, job=True),
    T("JUnit", TEST, job=True),
    T("Datadog", DEVOPS, job=True),
    T("Prometheus", DEVOPS, job=True),
    T("Grafana", DEVOPS, job=True),
    T("Splunk", DEVOPS, job=True),
    T("Elasticsearch", DB, job=True),
    T("CI/CD", DEVOPS, job=r"ci\s*/\s*cd"),
    # Resume skills only (not searched in job descriptions).
    T("Perl", LANG), T("Elixir", LANG), T("Haskell", LANG), T("PowerShell", LANG), T("HTML", LANG, ("HTML5",)),
    T("CSS", LANG, ("CSS3",)), T("MATLAB", LANG), T("Objective-C", LANG), T("Dart", LANG), T("Lua", LANG),
    T("R", LANG), T("C", LANG),
    T("React Native", FW), T("Svelte", FW), T("Next.js", FW, ("NextJS",)), T("Express", FW, ("Express.js", "ExpressJS")),
    T("ASP.NET", FW), T("Laravel", FW), T("jQuery", FW), T("Redux", FW), T("Tailwind CSS", FW, ("Tailwind",)),
    T("Bootstrap", FW), T("SQLAlchemy", FW), T("Pydantic", FW), T("Celery", FW),
    T("pandas", DATA), T("NumPy", DATA), T("scikit-learn", DATA, ("sklearn",)), T("TensorFlow", DATA), T("PyTorch", DATA),
    T("Tableau", DATA), T("Power BI", DATA, ("PowerBI",)), T("Excel", DATA, ("Microsoft Excel",)),
    T("SQLite", DB), T("SQL Server", DB, ("MSSQL", "Microsoft SQL Server")), T("Oracle Database", DB), T("DynamoDB", DB),
    T("Cassandra", DB), T("BigQuery", DB),
    T("Heroku", CLOUD), T("Nginx", CLOUD), T("Git", DEVOPS),
    T("Jest", TEST), T("Vitest", TEST),
    T("Jira", TOOLS), T("Figma", TOOLS), T("Postman", TOOLS),
    T("Maven", DEVOPS, ("Apache Maven",)), T("Allure", TEST, ("Allure Report", "Allure reporting")),
)

# Ordinary words, letters or short forms (names or aliases). Resume import accepts them only as an exact item in a
# skills list, never in running text; job cards use the explicit rules above.
AMBIGUOUS = {"Go", "R", "C", "Swift", "Rust", "Spring", "Express", "Node", "Rails", "Excel", "Vue", "Mongo", "REST",
             "JS", "TS", "Tailwind", "Spark", "Airflow", "Snowflake", "Cassandra", "Redux", "Bootstrap", "Jest",
             "Grafana", "Jira", "Postman", "Celery", "Flask", "Dart", "Lua", "Ruby", "Perl", "Oracle Database", "Cucumber",
             "Allure", "Maven"}

BY_NAME: dict[str, Tech] = {t.name: t for t in VOCABULARY}
ALIASES: dict[str, str] = {alias.lower(): t.name for t in VOCABULARY for alias in (t.name, *t.aliases)}  # lower -> canonical
