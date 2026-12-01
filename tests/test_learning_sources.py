"""End-to-end tests for theory study sources (PPTX, DOCX, PDF, MD) and grounded study notes."""

from __future__ import annotations

import io
import zipfile

from fastapi.testclient import TestClient

import app
from agent.tools import ToolContext, validate_and_execute_tool
from learning import obsidian, progress, schema, sources


def _make_sample_pptx(slides: list[tuple[str, list[str], str]]) -> bytes:
    """Build a minimal valid .pptx OOXML zip archive in memory."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, (title, bullets, notes_text) in enumerate(slides, start=1):
            paras = "".join(f"<a:p><a:r><a:t>{line}</a:t></a:r></a:p>" for line in [title, *bullets])
            slide_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f"<p:cSld><p:spTree><p:sp><p:txBody>{paras}</p:txBody></p:sp></p:spTree></p:cSld>"
                "</p:sld>"
            )
            zf.writestr(f"ppt/slides/slide{idx}.xml", slide_xml)
            if notes_text:
                notes_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                    f"<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{notes_text}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>"
                    "</p:notes>"
                )
                zf.writestr(f"ppt/notesSlides/notesSlide{idx}.xml", notes_xml)
    return buf.getvalue()


def _make_sample_docx(paragraphs: list[tuple[str, str]]) -> bytes:
    """Build a minimal valid .docx OOXML zip archive in memory."""
    buf = io.BytesIO()
    body_parts = []
    for style, text in paragraphs:
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        body_parts.append(f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>")
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_parts)}</w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def _make_sample_pdf(text: str) -> bytes:
    """Build a minimal valid single-page PDF with extractable text."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 50 750 Td ({escaped}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        b"5 0 obj << /Length "
        + str(len(stream)).encode()
        + b" >> stream\n"
        + stream
        + b"\nendstream endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode())
    out.extend(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode())
    return bytes(out)


def _seed_cyber_roadmap(temp_db):
    schema.init(temp_db.database_path)
    imported = progress.import_learning_path(
        name="Cybersecurity Essentials",
        modules=[
            {
                "name": "2. Network and Web Security",
                "topics": [
                    "2.3 MITM Attacks",
                    "2.4 Web Application Attacks – SQL Injection",
                    "2.7 DDoS Attacks",
                ],
            },
            {
                "name": "5. Cybersecurity Management",
                "topics": ["5.5 Zero Trust Security"],
            },
        ],
        category="technical",
        auto_generate_if_empty=False,
    )
    return imported["roadmap"]


def test_pptx_docx_and_pdf_extractors():
    pptx_bytes = _make_sample_pptx(
        [
            (
                "SQL Injection Basics",
                [
                    "Unsanitized user input manipulates SQL queries.",
                    "Use parameterized queries to prevent SQLi.",
                ],
                "Always emphasize prepared statements on the exam.",
            ),
            (
                "MITM Attacks",
                [
                    "Attacker intercepts communication between client and server.",
                    "TLS certificates defend against MITM.",
                ],
                "",
            ),
        ]
    )
    ftype, pptx_secs = sources.extract_document_sections("Unit2_WebSec.pptx", pptx_bytes)
    assert ftype == "pptx"
    assert len(pptx_secs) == 2
    assert pptx_secs[0]["label"] == "Slide 1"
    assert "parameterized queries" in pptx_secs[0]["text"]
    assert "prepared statements" in pptx_secs[0]["text"]

    docx_bytes = _make_sample_docx(
        [
            ("Heading1", "Zero Trust Security"),
            ("Normal", "Never trust, always verify every user and device inside the network."),
            ("Heading1", "DDoS Mitigation"),
            ("Normal", "Rate limiting and Anycast scrubbing absorb volumetric DDoS attacks."),
        ]
    )
    ftype_d, docx_secs = sources.extract_document_sections("ZeroTrust_Notes.docx", docx_bytes)
    assert ftype_d == "docx"
    assert len(docx_secs) == 2
    assert "Never trust, always verify" in docx_secs[0]["text"]
    assert "Anycast scrubbing" in docx_secs[1]["text"]

    pdf_bytes = _make_sample_pdf("DDoS Attacks overwhelm target servers with distributed botnet traffic.")
    ftype_p, pdf_secs = sources.extract_document_sections("Unit2_DDoS.pdf", pdf_bytes)
    assert ftype_p == "pdf"
    assert len(pdf_secs) == 1
    assert "distributed botnet traffic" in pdf_secs[0]["text"]


def test_ingest_pptx_matches_topics_generates_ai_notes_and_syncs_obsidian(temp_db, tmp_path):
    rm = _seed_cyber_roadmap(temp_db)
    vault = tmp_path / "ObsidianVault"
    vault.mkdir()
    obsidian.set_obsidian_config(str(vault), subfolder="Learning", organize_now=False)

    pptx_bytes = _make_sample_pptx(
        [
            (
                "Web Application Attacks - SQL Injection",
                [
                    "SQL Injection injects malicious SQL clauses into input fields.",
                    "Defense: parameterized queries, ORM binding, least-privilege DB accounts.",
                ],
                "High-frequency exam question.",
            ),
            (
                "MITM Attacks",
                [
                    "Man-in-the-Middle attacks intercept and alter traffic on untrusted Wi-Fi.",
                    "Defense: HTTPS/TLS, HSTS, certificate pinning.",
                ],
                "",
            ),
        ]
    )

    doc = sources.ingest_source_document(rm["id"], "Unit2_Network_Web.pptx", pptx_bytes)
    assert doc["file_type"] == "pptx"
    assert doc["section_count"] == 2
    matched_names = [m["topic_name"] for m in doc["matched_topics"]]
    assert any("SQL Injection" in n for n in matched_names)
    assert any("MITM" in n for n in matched_names)

    # Search slides via FTS5 RAG
    hits = sources.search_source_docs("parameterized queries SQL injection", roadmap_id=rm["id"])
    assert len(hits) >= 1
    assert hits[0]["filename"] == "Unit2_Network_Web.pptx"

    def fake_llm(_sys: str, user_prompt: str) -> str:
        assert "Unit2_Network_Web.pptx" in user_prompt
        return (
            "## Key Concepts & Definitions\n"
            "- **SQL Injection (SQLi):** Injecting untrusted SQL into query inputs *(Slide 1)*.\n\n"
            "## Detailed Study Notes\n"
            "- Prevent SQLi with parameterized queries and least-privilege DB roles.\n\n"
            "> [!question]- Quick Revision Check\n"
            "> 1. Why do parameterized queries prevent SQL injection?"
        )

    res = sources.generate_notes_from_sources(
        rm["id"],
        doc_id=doc["id"],
        use_ai=True,
        sync_obsidian=True,
        llm_fn=fake_llm,
    )
    assert res["generated_count"] >= 1
    assert res["obsidian_synced"] == res["generated_count"]
    first_note = res["notes"][0]
    assert first_note["used_ai"] is True
    assert "parameterized queries" in first_note["markdown"]

    # Verify Obsidian note exists and preserves human ## My Notes on re-sync
    obs_file = vault / first_note["obsidian_rel_path"]
    assert obs_file.exists()
    obs_file.write_text(
        obs_file.read_text(encoding="utf-8") + "\nMy handwritten exam tip: remember OWASP Top 10!\n",
        encoding="utf-8",
    )
    sources.generate_notes_from_sources(
        rm["id"],
        doc_id=doc["id"],
        use_ai=True,
        sync_obsidian=True,
        llm_fn=fake_llm,
    )
    assert "My handwritten exam tip: remember OWASP Top 10!" in obs_file.read_text(encoding="utf-8")


def test_http_upload_generate_search_and_agent_tools(temp_db):
    rm = _seed_cyber_roadmap(temp_db)
    client = TestClient(app.app)

    docx_bytes = _make_sample_docx(
        [
            ("Heading1", "Zero Trust Security"),
            (
                "Normal",
                "Zero Trust assumes breach and enforces continuous verification and micro-segmentation.",
            ),
        ]
    )

    resp = client.post(
        f"/api/learning/roadmaps/{rm['id']}/sources/upload",
        files=[
            (
                "files",
                (
                    "ZeroTrust_Lecture.docx",
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
            )
        ],
        data={"auto_notes": "true"},
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert len(payload["uploaded"]) == 1
    assert len(payload["generated_notes"]) == 1
    assert "Zero Trust" in payload["generated_notes"][0]["title"]

    # Search endpoint
    s_resp = client.post(
        "/api/learning/sources/search",
        json={"query": "micro-segmentation Zero Trust", "roadmap_id": rm["id"]},
    )
    assert s_resp.status_code == 200
    assert len(s_resp.json()["results"]) >= 1

    # Native agent tools
    ctx = ToolContext(deps=app.agent_deps, chat_id="default", channel="web")
    tool_search = validate_and_execute_tool(
        "search_study_sources",
        {"query": "continuous verification", "roadmap": "Cybersecurity Essentials"},
        ctx,
    )
    assert tool_search["status"] == "ok"
    assert len(tool_search["results"]) >= 1

    tool_notes = validate_and_execute_tool(
        "generate_study_notes_from_sources",
        {"roadmap": "Cybersecurity Essentials", "topic": "Zero Trust Security"},
        ctx,
    )
    assert tool_notes["status"] == "ok"
    assert tool_notes["generated_count"] == 1
    assert any(a.get("type") == "refresh" and "learning" in a.get("sections", []) for a in ctx.ui_actions)


def test_theory_study_folder_link_delta_sync_and_learning_mode(temp_db, tmp_path):
    """Linking a folder to a Theory roadmap scans PPTX/PDF/DOCX inside it just like Code Folder."""
    rm = _seed_cyber_roadmap(temp_db)
    client = TestClient(app.app)

    # 1. Switch roadmap to Theory mode via PATCH
    patch_resp = client.patch(f"/api/learning/roadmaps/{rm['id']}", json={"study_mode": "theory"})
    assert patch_resp.status_code == 200
    assert patch_resp.json()["study_mode"] == "theory"

    # 2. Drop slides, docx, and an Office lock file into a local study folder
    study_dir = tmp_path / "Cybersecurity_Slides"
    unit2_dir = study_dir / "Unit 2"
    unit2_dir.mkdir(parents=True)
    (unit2_dir / "SQLi_Lecture.pptx").write_bytes(
        _make_sample_pptx(
            [("SQL Injection", ["Use parameterized queries and prepared statements."], "Exam focus")]
        )
    )
    (study_dir / "ZeroTrust.docx").write_bytes(
        _make_sample_docx([("Heading1", "Zero Trust Security"), ("Normal", "Never trust, always verify.")])
    )
    # PowerPoint lock file must be ignored
    (study_dir / "~$SQLi_Lecture.pptx").write_bytes(b"lockfile")

    # 3. Link folder (reuses exact same /folder endpoint as Coding roadmaps)
    link_resp = client.put(
        f"/api/learning/roadmaps/{rm['id']}/folder",
        json={"folder_path": str(study_dir), "enabled": True},
    )
    assert link_resp.status_code == 200, link_resp.text
    sync_data = link_resp.json()["sync"]
    assert sync_data["mode"] == "theory"
    assert sync_data["total_files"] == 2
    assert sync_data["indexed_count"] == 2
    assert sync_data["skipped_count"] == 0

    # 4. Second sync with no changes skips both files cleanly via mtime + size delta
    sync2_resp = client.post(f"/api/learning/roadmaps/{rm['id']}/sync")
    assert sync2_resp.status_code == 200
    assert sync2_resp.json()["indexed_count"] == 0
    assert sync2_resp.json()["skipped_count"] == 2

    # 5. Drop a new PDF into the folder and sync -> picks up the new file automatically
    (study_dir / "DDoS_Overview.pdf").write_bytes(
        _make_sample_pdf("DDoS Attacks flood servers with distributed traffic.")
    )
    sync3_resp = client.post(f"/api/learning/roadmaps/{rm['id']}/sync")
    assert sync3_resp.status_code == 200
    assert sync3_resp.json()["total_files"] == 3
    assert sync3_resp.json()["indexed_count"] == 1
    assert sync3_resp.json()["skipped_count"] == 2

    # 6. Delete a file from folder -> removed from DB index on next sync (and original files never deleted on unlink)
    (study_dir / "DDoS_Overview.pdf").unlink()
    sync4_resp = client.post(f"/api/learning/roadmaps/{rm['id']}/sync")
    assert sync4_resp.status_code == 200
    assert sync4_resp.json()["total_files"] == 2
    assert sync4_resp.json()["removed_count"] == 1

    # 7. Learning Mode watches theory folders too and generates study notes
    from learning import learning_mode

    learning_mode.start_learning_mode(roadmap_id=rm["id"])
    lm_sync = learning_mode.sync_learning_mode_now(force=True, use_ai=False)
    assert len(lm_sync.get("generated_notes") or []) >= 1
    assert len(sources.list_study_notes(rm["id"])) >= 1
    learning_mode.stop_learning_mode(generate_notes=False)
