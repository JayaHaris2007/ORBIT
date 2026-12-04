"""Regression tests for grounded learning level context, improved memory keyword search
(aliases/stemming/typos), and planning/multi-domain prompt routing.
"""

import app
from agent.loop import _build_initial_messages, _build_ollama_chat_payload
from learning import progress


def _setup_cpp_roadmap():
    app.init_learning_module("local")
    imported = progress.import_learning_path(
        name="C++ with DSA",
        raw_text=(
            "Basics & Compilation\n"
            "Variables & Data Types\n"
            "Operators & Type Casting\n"
            "Input / Output\n"
            "Control Flow\n"
            "Functions\n"
            "Arrays\n"
            "Strings\n"
            "Linked Lists\n"
            "Polymorphism & Virtual Functions\n"
            "Abstract Classes\n"
            "Trees\n"
            "Graphs\n"
            "Dynamic Programming\n"
        ),
        category="technical",
    )
    rm_id = int(imported["roadmap"]["id"])
    detail = progress.get_roadmap(rm_id)
    topics_by_name = {t["name"]: t for t in detail["topics"]}
    for done_name in (
        "Basics & Compilation",
        "Variables & Data Types",
        "Operators & Type Casting",
        "Input / Output",
        "Control Flow",
    ):
        progress.set_topic_status(int(topics_by_name[done_name]["id"]), "completed")
    return rm_id


def test_grounded_learning_context_includes_completed_vs_unlearned_and_follows_up():
    _setup_cpp_roadmap()

    # 1. Spoken "C plus plus" + "learnt" + "DSA problem" must trigger grounded progress context
    ctx1 = progress.build_roadmap_level_context("give me some DSA problem till I learnt in C plus plus")
    assert "COMPLETED (user HAS learned ONLY these)" in ctx1
    assert "Control Flow" in ctx1
    assert "NOT YET LEARNED" in ctx1
    assert "Functions" in ctx1
    assert "STRICT LEVEL RULE" in ctx1

    # 2. Follow-up turn without tech keywords ("I mean like the interview level") stays grounded via history
    history = [
        {"role": "user", "content": "give me some DSA problem till I learnt in C plus plus"},
        {"role": "assistant", "content": "Here are some loop and control flow problems."},
    ]
    ctx2 = progress.build_roadmap_level_context("I mean like the interview level", history=history)
    assert "COMPLETED (user HAS learned ONLY these)" in ctx2
    assert "Control Flow" in ctx2

    # 3. _productivity_context handles "C++" and "C plus plus" properly
    p_cpp = app._productivity_context("give me problems in C++")
    p_spoken = app._productivity_context("give me problems till I learnt in C plus plus")
    assert "Completed in C++ with DSA:" in p_cpp
    assert "Completed in C++ with DSA:" in p_spoken

    # 4. Agent loop injects grounded learning context on follow-up turn + repeat_penalty
    msgs = _build_initial_messages("I mean like the interview level", history, [], app.agent_deps)
    assert "COMPLETED (user HAS learned ONLY these)" in msgs[0]["content"]
    _, payload, _ = _build_ollama_chat_payload(msgs, max_tokens=512)
    assert payload["options"]["repeat_penalty"] >= 1.1


def test_improved_memory_keyword_search_handles_aliases_stems_and_typos():
    app.memory_store.add_memory("I am learning C++ and practicing loops every evening")
    mem_cpp = app.memory_store.search_memories("what did I say about C plus plus")
    assert any("C++" in m["content"] for m in mem_cpp)
    mem_typo = app.memory_store.search_memories("practcing")
    assert any("practicing" in m["content"] for m in mem_typo)


def test_planning_advice_and_multidomain_prompts_not_hijacked_by_keyword_lists():
    _setup_cpp_roadmap()
    chat_id = app.memory_store.create_chat()["id"]
    app.memory_store.add_memory("My goal is to master C++ and DSA this semester")
    app.memory_store.create_habit("Morning DSA", "Code", 1)
    app.memory_store.create_reminder("Revise loops", "2026-11-27T08:00:00+05:30", None, chat_id)

    # 1. Planning, organizing, analyzing, and multi-domain prompts must reach the LLM (return None locally)
    llm_prompts = [
        "plan my next day and task to complete",
        "plan my habits for tomorrow",
        "organize my pending tasks and habits",
        "show my tasks and habits",
        "check my habits and reminders",
        "show my tasks and reminders",
        "prioritize my open tasks for tomorrow",
        "break down my pending task into steps",
        "make a timetable for my remaining tasks",
        "analyze my habits and learning progress",
        "help me plan my goals",
    ]
    for prompt in llm_prompts:
        res = app._handle_local_command(prompt, chat_id)
        assert res is None, f"Prompt {prompt!r} was wrongly hijacked by local handler: {res}"

    # 2. Explicit single-domain list commands still work deterministically
    assert app._handle_local_command("show my pending tasks", chat_id)[1] == "local-task-manager"
    assert app._handle_local_command("pending tasks", chat_id)[1] == "local-task-manager"
    assert app._handle_local_command("tasks", chat_id)[1] == "local-task-manager"
    assert app._handle_local_command("check my habits to complete", chat_id)[1] == "local-habit-manager"
    assert app._handle_local_command("pending habits", chat_id)[1] == "local-habit-manager"
    assert app._handle_local_command("show reminders", chat_id)[1] == "local-scheduler"
    assert app._handle_local_command("upcoming reminders", chat_id)[1] == "local-scheduler"
    assert app._handle_local_command("show my notes", chat_id)[1] == "local-memory"

    # 3. Planning prompts inject full live workspace snapshot (habits, tasks, reminders, analytics, learning)
    msgs = _build_initial_messages("plan my next day and task to complete", [], [], app.agent_deps)
    sys_prompt = msgs[0]["content"]
    assert "Live workspace snapshot:" in sys_prompt
    assert "Morning DSA" in sys_prompt
    assert "Pending tasks:" in sys_prompt
    assert "Revise loops" in sys_prompt
    assert "Gamification & analytics:" in sys_prompt
    assert "COMPLETED (user HAS learned ONLY these)" in sys_prompt
    assert "NOT YET LEARNED" in sys_prompt
