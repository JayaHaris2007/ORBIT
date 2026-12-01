"""End-to-end tests for Obsidian Vault integration and Learning Mode ON/OFF workflow."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

import app
from agent.confirm import ConfirmationManager
from agent.tools import ToolContext, validate_and_execute_tool
from learning import code_rag, learning_mode, obsidian, progress, schema
from services.llm import _productivity_context


def _setup_cpp_roadmap_and_folders(tmp_path: Path):
    """Create a fresh C++ roadmap linked to a temp code folder and temp Obsidian vault."""
    schema.init(app.DATABASE_PATH)
    rm = progress.import_learning_path(
        name="C++ with DSA",
        topics=["Basics & Compilation", "Control Flow", "Functions", "Pointers"],
        category="technical",
        auto_generate_if_empty=False,
    )
    rm_id = int(rm["roadmap"]["id"])

    code_dir = tmp_path / "cpp_practice"
    code_dir.mkdir()
    vault_dir = tmp_path / "MyObsidianVault"
    vault_dir.mkdir()
    # Ensure .obsidian and .trash exist so we verify they are ignored during search!
    (vault_dir / ".obsidian").mkdir()
    (vault_dir / ".obsidian" / "workspace.md").write_text("# secret config for loops", encoding="utf-8")
    (vault_dir / ".trash").mkdir()
    (vault_dir / ".trash" / "deleted_loops.md").write_text("# deleted loops note", encoding="utf-8")

    code_rag.link_folder_to_roadmap(rm_id, str(code_dir), sync_now=True)
    obsidian.set_obsidian_config(str(vault_dir), subfolder="Learning", auto_idle_generate=True)
    return rm_id, code_dir, vault_dir


def test_obsidian_safe_split_note_and_code_to_note_generation(temp_db, tmp_path):
    rm_id, code_dir, vault_dir = _setup_cpp_roadmap_and_folders(tmp_path)

    # Write substantive C++ loop practice code
    (code_dir / "for_loop.cpp").write_text(
        "#include <iostream>\nusing namespace std;\n"
        "int main() {\n"
        "    int sum = 0;\n"
        "    for (int i = 1; i <= 10; i++) {\n"
        "        sum += i;\n"
        "    }\n"
        "    cout << sum << endl;\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )

    llm_calls = []

    def fake_llm(sys_p: str, user_p: str) -> str:
        llm_calls.append(user_p)
        return (
            "## AI Study Notes (from your code)\n"
            "- **What you practiced:** Accumulating 1..10 using a `for` loop in `for_loop.cpp`.\n"
            "- **Key patterns & logic:** Counter variable `i` from 1 to 10 inclusive.\n"
            "- **Watch out for:** Off-by-one condition `<` vs `<=`.\n\n"
            "> [!question]- Quick Revision Check\n"
            "> 1. What is the final value of `sum` in `for_loop.cpp`?\n"
            "> 2. How would you rewrite this loop using `while`?"
        )

    res1 = obsidian.sync_roadmap_to_obsidian(rm_id, use_ai=True, llm_fn=fake_llm)
    assert res1["written_count"] == 1
    assert len(llm_calls) == 1

    note_path = Path(res1["written"][0]["abs_note_path"])
    assert note_path.exists()
    content1 = note_path.read_text(encoding="utf-8")
    assert "Control Flow" in content1
    assert "Accumulating 1..10" in content1
    assert "[[_Roadmap Index]]" in content1
    assert "[[Functions]]" in content1
    assert "<!--" not in content1  # No ugly raw HTML comments visible in Obsidian Live Preview!
    assert "-->" not in content1

    # Re-syncing without code changes must NOT call LLM again (hash deduplication!)
    res2 = obsidian.sync_roadmap_to_obsidian(rm_id, use_ai=True, llm_fn=fake_llm)
    assert res2["written_count"] == 0
    assert res2["unchanged_count"] == 1
    assert len(llm_calls) == 1

    # User writes personal notes inside ## My Notes -> MUST be preserved when code updates!
    user_line = "- My personal tip: always trace the first and last iteration on paper!"
    obsidian.append_user_note("Control Flow", user_line, roadmap_id=rm_id)

    # Now user adds a second file (while_loop.cpp) -> triggers regeneration of ORBIT block ONLY
    (code_dir / "while_loop.cpp").write_text(
        "#include <iostream>\nusing namespace std;\n"
        "int main() {\n"
        "    int n = 5;\n"
        "    while (n > 0) {\n"
        "        cout << n << endl;\n"
        "        n--;\n"
        "    }\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    res3 = obsidian.sync_roadmap_to_obsidian(rm_id, use_ai=True, llm_fn=fake_llm)
    assert res3["written_count"] == 1
    assert len(llm_calls) == 2

    updated_content = note_path.read_text(encoding="utf-8")
    assert user_line in updated_content  # User's personal note 100% preserved!
    assert "while_loop.cpp" in updated_content

    # Search Obsidian notes finds user's note AND ignores .obsidian / .trash
    hits = obsidian.search_obsidian_notes("loops iteration paper", limit=5)
    assert hits
    assert all(".obsidian" not in h["rel_path"] and ".trash" not in h["rel_path"] for h in hits)
    assert any("Control Flow.md" in h["rel_path"] for h in hits)


def test_learning_mode_on_off_lifecycle_and_xp(temp_db, tmp_path):
    rm_id, code_dir, vault_dir = _setup_cpp_roadmap_and_folders(tmp_path)

    # Pre-existing file BEFORE Learning Mode turns ON
    (code_dir / "hello.cpp").write_text(
        '#include <iostream>\nint main() { std::cout << "hi\\n"; std::cout << "bye\\n"; return 0; }\n',
        encoding="utf-8",
    )
    code_rag.sync_roadmap_folder(rm_id)

    # 1. Turn ON Learning Mode
    started = learning_mode.start_learning_mode(roadmap_id=rm_id)
    assert started["active"] is True
    assert started["already_active"] is False
    assert started["roadmap_name"] == "C++ with DSA"
    assert started["touched_files"] == []

    # 2. User writes new code while Learning Mode is ON
    (code_dir / "functions_practice.cpp").write_text(
        "#include <iostream>\nusing namespace std;\n"
        "int factorial(int n) {\n"
        "    if (n <= 1) return 1;\n"
        "    return n * factorial(n - 1);\n"
        "}\n"
        "int main() {\n"
        "    cout << factorial(5) << endl;\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )

    xp_before = temp_db.get_gamification()["xp"]

    # 3. Turn OFF Learning Mode -> generates Obsidian notes for changed file only, awards XP, returns recap
    stopped = learning_mode.stop_learning_mode(
        generate_notes=True,
        use_ai=True,
        llm_fn=lambda _s, _u: (
            "## AI Study Notes (from your code)\n- Practiced recursive `factorial` in `functions_practice.cpp`."
        ),
    )
    assert stopped["active"] is False
    assert stopped["was_active"] is True
    ended = stopped["ended_session"]
    assert "functions_practice.cpp" in ended["touched_files"]
    assert "hello.cpp" not in ended["touched_files"]  # Unchanged pre-existing file untouched!
    assert any(n["title"] == "Functions" for n in ended["generated_notes"])
    assert ended["xp_awarded"] == learning_mode.SESSION_PRACTICE_XP
    assert temp_db.get_gamification()["xp"] == xp_before + learning_mode.SESSION_PRACTICE_XP

    # Verify the generated Obsidian file exists on disk
    func_note = vault_dir / "Learning" / "C++ with DSA" / "Functions.md"
    assert func_note.exists()
    assert "factorial" in func_note.read_text(encoding="utf-8")


def test_learning_mode_chat_voice_commands_and_agent_tools(temp_db, tmp_path):
    rm_id, code_dir, vault_dir = _setup_cpp_roadmap_and_folders(tmp_path)
    chat_id = temp_db.create_chat()["id"]

    # Voice / Chat deterministic commands
    on_res = app._handle_local_command("turn on learning mode for C++ with DSA", chat_id)
    assert on_res is not None
    assert on_res[1] == "local-learning"
    assert "ON" in on_res[0]

    # Live LLM context reflects active Learning Mode
    ctx_text = _productivity_context("how is my study mode going?", history=[])
    assert "Learning Mode: ON" in ctx_text

    # Write a multi-line loop file during Learning Mode
    (code_dir / "for_loop.cpp").write_text(
        "#include <iostream>\n"
        "int main() {\n"
        "    int total = 0;\n"
        "    for (int i = 0; i < 5; i++) {\n"
        "        total += i;\n"
        "        std::cout << i << std::endl;\n"
        "    }\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )

    # Mid-session check via chat/voice command
    mid_res = app._handle_local_command("check my code updates", chat_id)
    assert mid_res is not None
    assert mid_res[1] == "local-learning"
    assert "Control Flow" in mid_res[0]

    # Turn OFF via chat/voice command
    off_res = app._handle_local_command("turn off learning mode", chat_id)
    assert off_res is not None
    assert off_res[1] == "local-learning"
    assert "OFF" in off_res[0]

    # Native Agent Tools work end-to-end
    ctx = ToolContext(deps=app.agent_deps, chat_id=chat_id, confirm_mgr=ConfirmationManager())

    t_add = validate_and_execute_tool(
        "add_obsidian_note",
        {"title": "Control Flow", "content": "Watch out for infinite while loops", "roadmap": "C++ with DSA"},
        ctx,
    )
    assert t_add["status"] == "ok"

    t_search = validate_and_execute_tool(
        "search_obsidian_notes",
        {"query": "infinite while loops"},
        ctx,
    )
    assert t_search["status"] == "ok"
    assert len(t_search["results"]) >= 1
    assert "Control Flow.md" in t_search["results"][0]["file"]

    t_start = validate_and_execute_tool("start_learning_mode", {"roadmap": "C++ with DSA"}, ctx)
    assert t_start["status"] == "ok"
    assert t_start["active"] is True

    t_stop = validate_and_execute_tool("stop_learning_mode", {"generate_notes": True}, ctx)
    assert t_stop["status"] == "ok"
    assert t_stop["active"] is False


def test_obsidian_and_learning_mode_rest_api(temp_db, tmp_path):
    rm_id, code_dir, vault_dir = _setup_cpp_roadmap_and_folders(tmp_path)
    (code_dir / "pointers.cpp").write_text(
        "#include <iostream>\n"
        "int main() {\n"
        "    int x = 42;\n"
        "    int* ptr = &x;\n"
        "    std::cout << *ptr << std::endl;\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )

    client = TestClient(app.app)
    # GET /api/learning/obsidian
    r_obs = client.get("/api/learning/obsidian")
    assert r_obs.status_code == 200
    assert r_obs.json()["configured"] is True

    # PATCH /api/learning/obsidian
    r_patch = client.patch("/api/learning/obsidian", json={"auto_idle_generate": False})
    assert r_patch.status_code == 200
    assert r_patch.json()["auto_idle_generate"] is False

    # POST /api/learning/obsidian/sync
    r_sync = client.post("/api/learning/obsidian/sync", json={"roadmap_id": rm_id, "use_ai": False})
    assert r_sync.status_code == 200
    assert r_sync.json()["written_count"] >= 1

    # POST /api/learning/obsidian/search
    r_search = client.post("/api/learning/obsidian/search", json={"query": "pointers"})
    assert r_search.status_code == 200
    assert len(r_search.json()["results"]) >= 1

    # Learning Mode REST start -> status -> stop
    r_on = client.post("/api/learning/mode/start", json={"roadmap_id": rm_id})
    assert r_on.status_code == 200
    assert r_on.json()["active"] is True

    r_st = client.get("/api/learning/mode")
    assert r_st.status_code == 200
    assert r_st.json()["active"] is True

    r_off = client.post("/api/learning/mode/stop", json={"generate_notes": True, "use_ai": False})
    assert r_off.status_code == 200
    assert r_off.json()["active"] is False


def test_generate_notes_catches_up_already_completed_topics_and_keeps_learning_mode_on(temp_db, tmp_path):
    """Regression: turning ON Learning Mode and asking to generate notes for already-completed
    concepts + solved problems must catch up all missing notes AND keep Learning Mode ON."""
    rm_id, code_dir, vault_dir = _setup_cpp_roadmap_and_folders(tmp_path)
    chat_id = temp_db.create_chat()["id"]

    # Pre-existing practiced code & completed topics BEFORE Learning Mode starts
    (code_dir / "prime_or_not.cpp").write_text(
        "#include <iostream>\n"
        "int main() {\n"
        "    int n = 7;\n"
        "    bool isPrime = true;\n"
        "    for (int i = 2; i * i <= n; i++) {\n"
        "        if (n % i == 0) isPrime = false;\n"
        "    }\n"
        "    std::cout << isPrime << std::endl;\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    code_rag.sync_roadmap_folder(rm_id)

    # Mark Basics & Compilation (no code file) and Control Flow (has prime_or_not.cpp) completed
    rm = progress.get_roadmap(rm_id)
    for t in rm["topics"]:
        if t["name"] in {"Basics & Compilation", "Control Flow"}:
            progress.update_topic(t["id"], status="completed")

    # 1. Turn ON learning mode (zero edits happen after this)
    on_res = app._handle_local_command("turn on learning mode", chat_id)
    assert on_res is not None and "ON" in on_res[0]

    # 2. Ask with typo + natural phrasing to generate notes for completed concepts & solved problems
    gen_res = app._handle_local_command(
        "geanrate the notes till concepts till i completed and DSA problem i solved",
        chat_id,
    )
    assert gen_res is not None
    assert gen_res[1] == "local-learning"
    assert "Control Flow" in gen_res[0]
    assert "Basics & Compilation" in gen_res[0]
    assert "still **ON**" in gen_res[0]

    # Learning Mode MUST still be ON (never mistakenly turned OFF!)
    assert learning_mode.get_learning_mode_status()["active"] is True

    # Both notes must exist on disk in the Obsidian vault
    cf_note = vault_dir / "Learning" / "C++ with DSA" / "Control Flow.md"
    bc_note = vault_dir / "Learning" / "C++ with DSA" / "Basics & Compilation.md"
    assert cf_note.exists()
    assert bc_note.exists()
    assert "prime_or_not.cpp" in cf_note.read_text(encoding="utf-8")

    # Asking again immediately reports everything is already up to date (hash deduplication)
    gen_again = app._handle_local_command("generate notes", chat_id)
    assert gen_again is not None
    assert "already up to date" in gen_again[0].lower()
