import datetime

import streamlit as st

from pawpal_ai import AgentResult, CareAgent, make_client
from pawpal_system import Owner, Pet, Scheduler, Task

st.set_page_config(page_title="PawPal+", page_icon="🐾", layout="centered")

st.title("🐾 PawPal+")
st.caption("Describe your day in plain English and let the AI plan it, or build a schedule by hand.")

# Streamlit reruns this whole script on every click, so keep the Owner in session_state.
# Only create it the first time; after that, reuse the same object (and its pets/tasks).
if "owner" not in st.session_state:
    st.session_state.owner = Owner(name="Jordan", available_minutes=60)

owner: Owner = st.session_state.owner


# --- AI Care Assistant ----------------------------------------------------
@st.cache_resource
def get_agent(use_rag: bool) -> CareAgent:
    """One agent per RAG setting, reused across reruns. Uses Gemini if GEMINI_API_KEY is set."""
    return CareAgent(client=make_client(), use_rag=use_rag)


def show_ai_result(result: AgentResult) -> None:
    """Show the agent's plan, its reasoning, and a button to accept it."""
    if result.status in ("rejected", "needs_vet"):
        st.error(("🚑 " if result.status == "needs_vet" else "") + result.message)
        for citation in result.citations:
            st.caption(f"From {citation['source']}: {citation['excerpt']}")
        return
    if result.status == "no_tasks":
        st.info(result.message)
        for note in result.notes:
            st.caption(note)
        return

    st.success(f"**{result.message}**")
    st.progress(result.confidence, text=f"Confidence: {result.confidence:.2f} ({result.confidence_label})")
    st.table(
        [
            {
                "Time": task["scheduled_time"],
                "Set time": task["time"] or "any",
                "Pet": task["pet"],
                "Task": task["title"],
                "Minutes": task["duration_minutes"],
                "Priority": task["priority"],
                "Source": task["source"] or "none",
            }
            for task in result.schedule
        ]
    )
    if result.skipped:
        st.warning(
            "**Didn't fit:** "
            + ", ".join(f"{t['title']} for {t['pet']} ({t['duration_minutes']} min, {t['priority']})" for t in result.skipped)
        )
    for issue in result.issues:
        st.warning(f"⚠️ {issue}")
    for note in result.notes:
        st.info(note)

    with st.expander("Why this plan?"):
        st.text(result.explanation)
    if result.citations:
        with st.expander(f"Sources used ({len(result.citations)})"):
            for citation in result.citations:
                st.markdown(f"**{citation['source']}**: {citation['excerpt']}")
    with st.expander(f"Agent trace ({len(result.trace)} steps)"):
        for step in result.trace:
            st.markdown(f"**{step['step']}. {step['stage']}**: {step['summary']}")
            if step.get("details"):
                st.json(step["details"], expanded=False)
        if result.trace_file:
            st.caption(f"Saved to {result.trace_file}")

    st.caption("Review the plan above. Nothing is saved to your pets until you accept it.")
    if st.button("✅ Add these tasks to my pets"):
        added = result.apply_to_owner(owner)
        st.session_state.pop("ai_result", None)
        st.session_state.flash = f"Added {added} tasks from the AI plan. See them in the Manual planner tab."
        st.rerun()


tab_ai, tab_manual = st.tabs(["🤖 AI Care Assistant", "📝 Manual planner"])

with tab_ai:
    agent = get_agent(st.session_state.get("use_rag", True))
    st.caption(f"Planner: **{agent.client.name}**" + ("" if "gemini" in agent.client.name else
               " (add a GEMINI_API_KEY to .env to use Gemini)"))
    request = st.text_area(
        "Describe your pets and what they need today",
        placeholder="I have 90 minutes. Rex is my dog and needs his meds at 9 and a long walk. "
        "Luna the cat needs breakfast at 8 and brushing if there's time.",
        height=110,
    )
    col1, col2, col3 = st.columns(3)
    with col1:
        ai_minutes = st.number_input("Default minutes", min_value=5, max_value=1440, value=max(owner.available_minutes, 5), step=5,
                                     help="Used if your request doesn't say how much time you have.")
    with col2:
        ai_start = st.time_input("Default start", value=datetime.time(8, 0), step=datetime.timedelta(minutes=15), key="ai_start")
    with col3:
        st.checkbox("Use care knowledge (RAG)", value=True, key="use_rag",
                    help="Look up care guidelines and notes before planning. Turn off to compare.")
    if st.button("Plan my day", type="primary"):
        with st.spinner("Retrieving care notes, planning, and checking the plan..."):
            st.session_state.ai_result = agent.run(
                request,
                known_pets=[{"name": pet.name, "species": pet.species} for pet in owner.pets],
                available_minutes=int(ai_minutes),
                start_time=ai_start.strftime("%H:%M"),
            )
    if "ai_result" in st.session_state:
        show_ai_result(st.session_state.ai_result)

with tab_manual:

    # --- Owner ---------------------------------------------------------------
    st.subheader("Owner")
    col1, col2 = st.columns(2)
    with col1:
        owner.name = st.text_input("Owner name", value=owner.name)
    with col2:
        owner.available_minutes = int(
            st.number_input(
                "Minutes available today", min_value=0, max_value=1440, value=owner.available_minutes, step=5
            )
        )

    # --- Pets ----------------------------------------------------------------
    st.subheader("Pets")
    with st.form("add_pet", clear_on_submit=True):
        col1, col2, col3 = st.columns([2, 1, 1])
        with col1:
            pet_name = st.text_input("Pet name")
        with col2:
            species = st.selectbox("Species", ["dog", "cat", "other"])
        with col3:
            age = st.number_input("Age", min_value=0, max_value=40, value=0)
        if st.form_submit_button("Add pet"):
            pet_name = pet_name.strip()
            if not pet_name:
                st.error("Please enter a pet name.")
            elif any(pet.name == pet_name for pet in owner.pets):
                st.error(f"You already have a pet named {pet_name}.")
            else:
                owner.add_pet(Pet(name=pet_name, species=species, age=int(age)))
                st.success(f"Added {pet_name}.")

    if owner.pets:
        st.table(
            [{"Name": pet.name, "Species": pet.species, "Age": pet.age, "Tasks": len(pet.tasks)} for pet in owner.pets]
        )
    else:
        st.info("No pets yet. Add one above.")

    def show_conflicts(scheduler: Scheduler) -> None:
        """Show any time conflicts as one warning, with what overlaps and what to do about it."""
        conflicts = scheduler.detect_conflicts()
        if not conflicts:
            return
        plural = "s" if len(conflicts) > 1 else ""
        st.warning(
            f"**⚠️ {len(conflicts)} time conflict{plural} today.** You can't be in two places at once:\n\n"
            + "\n".join(f"- {conflict}" for conflict in conflicts)
            + "\n\nChange one task's time, or ignore this if you can do both together (like setting down two food bowls).",
        )


    def task_rows(tasks: list[Task]) -> list[dict]:
        """Turn tasks into table rows for st.table."""
        return [
            {
                "Time": task.time or "any",
                "Pet": task.pet_name,
                "Task": task.title,
                "Minutes": task.duration_minutes,
                "Priority": task.priority,
                "Repeats": task.frequency,
                "Due": task.due_date.strftime("%a %b %d"),
                "Status": "✅ done" if task.completed else "to do",
            }
            for task in tasks
        ]


    # --- Tasks ---------------------------------------------------------------
    st.subheader("Tasks")
    if not owner.pets:
        st.caption("Add a pet first, then you can give it care tasks.")
    else:
        with st.form("add_task", clear_on_submit=True):
            col1, col2 = st.columns(2)
            with col1:
                pet_choice = st.selectbox("For pet", [pet.name for pet in owner.pets])
                task_title = st.text_input("Task title", placeholder="Morning walk")
                category = st.selectbox("Category", ["walk", "feeding", "meds", "grooming", "enrichment", "general"])
                has_time = st.checkbox("Must happen at a set time")
                task_time = st.time_input("Set time", value=datetime.time(8, 0), step=datetime.timedelta(minutes=15))
            with col2:
                duration = st.number_input("Duration (minutes)", min_value=1, max_value=240, value=20)
                priority = st.selectbox("Priority", ["low", "medium", "high"], index=2)
                frequency = st.selectbox("Repeats", ["daily", "weekly", "once"])
            if st.form_submit_button("Add task"):
                if not task_title.strip():
                    st.error("Please enter a task title.")
                else:
                    pet = next(pet for pet in owner.pets if pet.name == pet_choice)
                    pet.add_task(
                        Task(
                            title=task_title.strip(),
                            duration_minutes=int(duration),
                            priority=priority,
                            category=category,
                            frequency=frequency,
                            time=task_time.strftime("%H:%M") if has_time else None,
                        )
                    )
                    st.session_state.flash = f"Added '{task_title.strip()}' for {pet.name}."
                    st.rerun()  # rerun so the pets table above shows the new task count

        if "flash" in st.session_state:
            st.success(st.session_state.pop("flash"))

        if owner.get_all_tasks():
            # Filter and sort with the logic layer: Owner.filter_tasks + Scheduler.sort_by_time / sort_tasks.
            col1, col2, col3 = st.columns(3)
            with col1:
                pet_filter = st.selectbox("Show pet", ["All pets"] + [pet.name for pet in owner.pets])
            with col2:
                status_filter = st.selectbox("Show", ["To do", "Done", "All"])
            with col3:
                sort_choice = st.selectbox("Sort by", ["Time of day", "Priority"])

            tasks = owner.filter_tasks(
                pet_name=None if pet_filter == "All pets" else pet_filter,
                completed={"To do": False, "Done": True, "All": None}[status_filter],
            )
            sorter = Scheduler(owner)
            tasks = sorter.sort_by_time(tasks) if sort_choice == "Time of day" else sorter.sort_tasks(tasks)

            if tasks:
                st.table(task_rows(tasks))
            else:
                st.info("No tasks match these filters.")

            show_conflicts(Scheduler(owner))
        else:
            st.info("No tasks yet. Add one above.")

        pending = owner.filter_tasks(completed=False)
        if pending:
            with st.form("complete_task"):
                labels = [f"{task.pet_name}: {task.title} (due {task.due_date:%a %b %d})" for task in pending]
                choice = st.selectbox("Mark a task complete", range(len(pending)), format_func=lambda i: labels[i])
                if st.form_submit_button("Mark complete"):
                    task = pending[choice]
                    pet = next(pet for pet in owner.pets if pet.name == task.pet_name)
                    next_task = pet.complete_task(task)  # recurring tasks get their next copy added
                    if next_task is not None:
                        st.session_state.flash = (
                            f"Done! Next '{task.title}' for {pet.name} is due {next_task.due_date:%a %b %d}."
                        )
                    else:
                        st.session_state.flash = f"Done! '{task.title}' for {pet.name} won't repeat."
                    st.rerun()  # rerun so the task table above shows the change

    st.divider()

    # --- Schedule ------------------------------------------------------------
    st.subheader("Build Schedule")
    start = st.time_input("Start time", value=datetime.time(8, 0), step=datetime.timedelta(minutes=15))

    if st.button("Generate schedule", type="primary"):
        scheduler = Scheduler(owner, start_time=start.strftime("%H:%M"))
        scheduler.build_plan()

        if not scheduler.planned and not scheduler.skipped:
            st.info("There are no tasks due today to schedule.")
        else:
            used = sum(task.duration_minutes for task in scheduler.planned)
            st.success(
                f"**Today's schedule for {owner.name}:** {len(scheduler.planned)} tasks, "
                f"{used} of {owner.available_minutes} minutes planned."
            )
            conflict_count = len(scheduler.detect_conflicts())
            if conflict_count:
                st.warning(f"⚠️ {conflict_count} time conflict(s) among today's tasks. See the details under Tasks above.")
            if scheduler.planned:
                st.table(
                    [
                        {
                            "Time": task.scheduled_time,
                            "Task": task.title,
                            "Pet": task.pet_name,
                            "Minutes": task.duration_minutes,
                            "Priority": task.priority,
                        }
                        for task in scheduler.planned
                    ]
                )
                st.caption("Tasks are ordered by priority (high first, then shortest) and run back to back from the start time.")
            if scheduler.skipped:
                st.warning(
                    f"**Didn't fit in your {owner.available_minutes} minutes:** "
                    + ", ".join(f"{task.title} for {task.pet_name} ({task.duration_minutes} min, {task.priority})" for task in scheduler.skipped)
                    + ". Add more time above or lower another task's priority."
                )
            with st.expander("Why this plan?"):
                st.text(scheduler.explain_plan())
