"""Tests for LLM-assisted and hierarchical deterministic learning syllabus organization."""

from __future__ import annotations

import json

import app
from agent.tools import ToolContext, validate_and_execute_tool
from learning import organizer, progress, schema

CYBERSECURITY_SYLLABUS = """create new Learning Path

Cybersecurity essentials

1. Introduction to Cybersecurity
1.1 Fundamentals of Cyberspace and Computer Security
1.2 Cybersecurity Concepts
1.3 Security Architecture, Types of Security
1.4 Basic Security Model
1.5 Security Attacks and Services
1.6 Challenges in Cyberspace
2. Network and Web Security
2.1 Network Security Fundamentals and Threats
2.2 Session Hijacking
2.3 MITM Attacks
2.4 Web Application Attacks – SQL Injection
2.5 SSL/TLS Overview
2.6 Wireless Network Security
2.7 DDoS Attacks
2.8 Denial of Service (DoS)
3. System and Endpoint Security
3.1 OS Security Principles
3.2 Malware – Virus and Worm
3.3 Malware – Trojan and Ransomware
3.4 Malware – Spyware
3.5 Endpoints and Device Security
3.6 Brute Force and Dictionary Attacks
3.7 Authentication and Access Control Mechanisms
4. Cyber Threats and Cybercrimes
4.1 Classification of Cyber Threats and Cybercrimes
4.2 Cybercrimes Against Individuals, Women and Children
4.3 Financial Fraud and Identity Theft
4.4 Social Engineering – Phishing
4.5 Social Engineering – Spear Phishing and Spoofing
4.6 Zero Day
4.7 Zero Click Attacks
4.8 Cybercriminals – Modus Operandi
4.9 Reporting and Mitigation of Cybercrimes
5. Cybersecurity Management and Incident Analysis
5.1 Security Policies and Risk Management
5.2 Incident Response and Handling
5.3 Business Continuity and Disaster Recovery
5.4 Ethics in Cybersecurity
5.5 Zero Trust Security
5.6 Cloud Security and IoT Security
5.7 Intrusion Detection and Prevention Tools
5.8 Case Studies – Major Cyber Attacks
5.9 Analysis of Cybercrime Incidents
5.10 Mitigation Strategies

that all"""


def test_parse_cybersecurity_syllabus_extracts_title_modules_and_40_topics():
    parsed = organizer.parse_structured_learning_path(CYBERSECURITY_SYLLABUS)
    assert parsed["name"] == "Cybersecurity essentials"
    assert not organizer.is_junk_roadmap_name(parsed["name"])
    assert len(parsed["modules"]) == 5
    assert [m["name"] for m in parsed["modules"]] == [
        "1. Introduction to Cybersecurity",
        "2. Network and Web Security",
        "3. System and Endpoint Security",
        "4. Cyber Threats and Cybercrimes",
        "5. Cybersecurity Management and Incident Analysis",
    ]
    assert [len(m["topics"]) for m in parsed["modules"]] == [6, 8, 7, 9, 10]
    assert len(parsed["flat_topics"]) == 40
    # Filler and title lines must never leak into topics
    low_topics = [t.lower() for t in parsed["flat_topics"]]
    assert "that all" not in low_topics
    assert "cybersecurity essentials" not in low_topics
    assert "create new" not in low_topics


def test_chat_command_organizes_cybersecurity_syllabus_into_learning_section(temp_db):
    schema.init(temp_db.database_path)
    chat_id = temp_db.create_chat(title="Syllabus test")["id"]

    res = app._handle_local_command(CYBERSECURITY_SYLLABUS, chat_id)
    assert res is not None
    reply, provider = res
    assert provider == "local-learning"
    assert "Cybersecurity essentials" in reply
    assert "create new" not in reply.lower()
    assert "5 modules" in reply
    assert "40 topics" in reply

    roadmaps = progress.roadmap_summaries()
    assert len(roadmaps) == 1
    rm = roadmaps[0]
    assert rm["name"] == "Cybersecurity essentials"
    assert rm["topic_count"] == 40

    detail = progress.get_roadmap(rm["id"])
    assert detail is not None
    modules = {t["module"] for t in detail["topics"]}
    assert "1. Introduction to Cybersecurity" in modules
    assert "5. Cybersecurity Management and Incident Analysis" in modules


def test_llm_organizer_creates_clean_modules_from_llm_json(temp_db):
    schema.init(temp_db.database_path)

    def fake_llm(_sys: str, _usr: str) -> str:
        return json.dumps(
            {
                "roadmap_name": "Docker & Kubernetes Mastery",
                "category": "technical",
                "description": "Hands-on containerization and orchestration roadmap.",
                "modules": [
                    {"name": "1. Containers", "topics": ["Dockerfiles", "Images & Layers", "Compose"]},
                    {"name": "2. Kubernetes", "topics": ["Pods & Deployments", "Services & Ingress"]},
                ],
            }
        )

    raw = (
        "create new learning path\n"
        "Docker & Kubernetes\n"
        "- Dockerfiles\n- Images & Layers\n- Compose\n"
        "- Pods & Deployments\n- Services & Ingress\nthat all"
    )
    imported = organizer.organize_and_import_learning_path(raw, use_llm=True, llm_fn=fake_llm)
    assert imported["organized_by"] == "llm"
    assert imported["roadmap"]["name"] == "Docker & Kubernetes Mastery"
    assert imported["module_count"] == 2
    assert imported["topic_count"] == 5


def test_llm_organizer_completeness_guard_prevents_silent_truncation(temp_db):
    schema.init(temp_db.database_path)

    def truncated_llm(_sys: str, _usr: str) -> str:
        # Simulates a small local 4B model that drops 37 of 40 topics
        return json.dumps(
            {
                "roadmap_name": "Cybersecurity Essentials",
                "category": "technical",
                "description": "Core concepts of network, system, and incident security.",
                "modules": [
                    {
                        "name": "1. Introduction",
                        "topics": ["Fundamentals", "Concepts", "Security Model"],
                    }
                ],
            }
        )

    imported = organizer.organize_and_import_learning_path(
        CYBERSECURITY_SYLLABUS, use_llm=True, llm_fn=truncated_llm
    )
    assert imported["organized_by"] == "llm+parser"
    assert imported["roadmap"]["name"] == "Cybersecurity Essentials"
    assert imported["module_count"] == 5
    assert imported["topic_count"] == 40


def test_agent_tool_create_learning_roadmap_accepts_modules(temp_db):
    schema.init(temp_db.database_path)
    ctx = ToolContext(deps=app.agent_deps, chat_id="default", channel="web")

    res = validate_and_execute_tool(
        "create_learning_roadmap",
        {
            "name": "Rust Systems Programming",
            "category": "technical",
            "description": "Learn safe systems programming in Rust.",
            "modules": [
                {"name": "1. Ownership", "topics": ["Borrowing", "Lifetimes"]},
                {"name": "2. Concurrency", "topics": ["Threads", "Async Tokio"]},
            ],
        },
        ctx,
    )
    assert res["status"] == "ok"
    assert res["roadmap"]["name"] == "Rust Systems Programming"
    assert res["roadmap"]["module_count"] == 2
    assert res["roadmap"]["topic_count"] == 4
    assert any(a.get("type") == "refresh" and "learning" in a.get("sections", []) for a in ctx.ui_actions)
    assert any(a.get("type") == "navigate" and a.get("page") == "learning" for a in ctx.ui_actions)


def test_flat_topic_list_remains_backwards_compatible(temp_db):
    schema.init(temp_db.database_path)
    imported = progress.import_learning_path(
        raw_text="Python Basics:\nVariables & Types\nLoops & Conditionals\nFunctions & Scope"
    )
    assert imported["roadmap"]["name"] == "Python Basics"
    assert imported["topic_count"] == 3
    assert imported["module_count"] == 0
    assert all(t["module"] == "" for t in imported["added_topics"])
