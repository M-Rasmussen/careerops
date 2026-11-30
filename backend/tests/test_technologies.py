"""The shared technology vocabulary and the two matching policies built on it (job cards and resume skills)."""

from app.services.job_insights import technologies
from app.services.resume import skills
from app.services.technologies import ALIASES, AMBIGUOUS, BY_NAME, VOCABULARY


def test_vocabulary_has_unique_names_and_aliases() -> None:
    names = [t.name for t in VOCABULARY]
    aliases = [a.lower() for t in VOCABULARY for a in (t.name, *t.aliases)]
    assert len(names) == len(set(names)) == len(BY_NAME)
    assert len(aliases) == len(set(aliases)) == len(ALIASES)  # no alias silently points at two technologies
    assert AMBIGUOUS <= {a for t in VOCABULARY for a in (t.name, *t.aliases)}


def test_job_and_resume_use_the_same_canonical_names() -> None:
    text = ("Python, Java, JavaScript, Go, C#, C++, .NET, Ruby on Rails, Rust, Swift, PostgreSQL, MongoDB, Kafka, Spark, GCP, "
            "k8s, Bash, React, Angular, Vue.js, Node.js, Flask, Spring Boot, Spring Framework, REST APIs, gRPC, micro-services, "
            "Datadog, Splunk, CI/CD")
    found = technologies(text)
    assert len(found) > 25
    for name in found:  # every job-card technology is a skill name the resume import would produce
        assert skills.lookup(name) == name and name in BY_NAME


def test_job_cards_keep_their_context_rules_order_and_renamed_entries() -> None:
    assert technologies("JavaScript and Java Script") == ["JavaScript"]  # Java never inside JavaScript
    assert technologies("Java (Spring Boot)") == ["Java", "Spring Boot"]
    assert technologies("PostgreSQL and Postgres") == ["PostgreSQL"]  # SQL never inside PostgreSQL; one entry per technology
    assert technologies("We use Go, Python") == ["Python", "Go"]  # vocabulary order, not text order
    assert technologies("Ready to go to market. Golang preferred") == ["Go"]
    assert technologies("swift delivery, a flask of tea, spark joy") == []  # plain words don't count
    assert technologies("Swift, Flask and Spark") == ["Swift", "Spark", "Flask"]
    assert technologies("GCP or Google Cloud Platform") == ["Google Cloud"]
    assert technologies("Ruby on Rails") == ["Ruby", "Ruby on Rails"]
    assert technologies("Vue and VueJS") == ["Vue.js"]
    assert technologies("Spring Framework") == ["Spring"]
    assert technologies("AngularJS, node, React Native") == ["React"]  # unchanged: no AngularJS, bare node, React Native
    assert technologies("Kafka, gRPC, Datadog, Splunk, microservices") == ["Kafka", "gRPC", "Microservices", "Datadog", "Splunk"]
    assert technologies("pandas, Excel, Jira") == []  # resume-only entries never appear on job cards
    assert technologies(None) == []


def test_resume_matching_keeps_its_policy_and_gains_the_former_job_only_entries() -> None:
    assert skills.find_in_text("Built Kafka consumers and gRPC services; dashboards in Datadog and Splunk; microservices") == [
        "Kafka", "gRPC", "Datadog", "Splunk", "Microservices"]  # first-mention order
    assert skills.find_in_text("JavaScript, then Java; PostgreSQL, then SQL; Postgres again") == ["JavaScript", "Java", "PostgreSQL", "SQL"]
    assert skills.find_in_text("We go to market in Go with Golang, Swift and Excel") == []  # ambiguous words: lists only
    assert (skills.lookup("Go"), skills.lookup("go"), skills.lookup("GCP"), skills.lookup("rails")) == ("Go", None, "Google Cloud", "Ruby on Rails")
    assert skills.category("Kafka") == "Data and Analytics" and skills.category("Python") == "Programming Languages"
