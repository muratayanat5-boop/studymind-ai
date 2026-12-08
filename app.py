import os
import json
import hmac
from datetime import date, timedelta, datetime

import streamlit as st
from google import genai
from google.genai import types

MODEL = "gemini-3.5-flash-lite"
BACKUP_MODEL = "gemini-3.1-flash-lite"

st.set_page_config(page_title="StudyMind AI", page_icon="🧠", layout="wide")


# ---------- Вход по логину и паролю ----------
def check_login():
    if st.session_state.get("auth"):
        return True

    right_user = os.environ.get("APP_USER")
    right_password = os.environ.get("APP_PASSWORD")

    st.title("🧠 StudyMind AI")
    st.caption("Вход для тестирования · Команда MindCreators · АЖиОЗ 25-16")

    if not right_user or not right_password:
        st.error("Логин и пароль не настроены администратором. Вход невозможен.")
        return False

    with st.form("login_form"):
        login = st.text_input("Логин")
        password = st.text_input("Пароль", type="password")
        ok = st.form_submit_button("Войти", use_container_width=True)

    if ok:
        user_ok = hmac.compare_digest(login.encode("utf-8"), right_user.encode("utf-8"))
        pass_ok = hmac.compare_digest(password.encode("utf-8"), right_password.encode("utf-8"))
        if user_ok and pass_ok:
            st.session_state.auth = True
            st.rerun()
        else:
            st.error("Неверный логин или пароль.")
    return False


if not check_login():
    st.stop()

if "tasks" not in st.session_state:
    st.session_state.tasks = []
if "plan" not in st.session_state:
    st.session_state.plan = None
if "model_used" not in st.session_state:
    st.session_state.model_used = ""

DIFFICULTY = {1: "Очень лёгкое", 2: "Лёгкое", 3: "Среднее", 4: "Сложное", 5: "Очень сложное"}
PRIORITY_ICON = {"Высокий": "🔴", "Средний": "🟡", "Низкий": "🟢"}


# ---------- Работа с Gemini ----------
def build_prompt(tasks, free_hours, my_order):
    lines = []
    for t in tasks:
        line = "- " + t["title"]
        line += " | дедлайн: " + t["deadline"].isoformat()
        line += " | сложность: " + str(t["difficulty"]) + "/5"
        line += " | нужно часов: " + str(t["hours"])
        lines.append(line)
    tasks_text = "\n".join(lines)

    order_rule = ""
    if my_order:
        order_rule = ("Студент сам задал порядок: выполняй задания в порядке списка. "
                      "Если из-за этого дедлайн под угрозой, напиши об этом в поле \"warning\".")

    return f"""Ты — помощник студента по планированию учёбы. Сегодня {date.today().isoformat()}.
У студента есть {free_hours} свободных часов на учёбу в день.

Задания:
{tasks_text}

{order_rule}

Сделай четыре вещи:
1. Проанализируй каждое задание: определи приоритет ("Высокий", "Средний" или "Низкий") с учётом
   близости дедлайна, сложности и нужного времени; отметь, требует ли оно срочного выполнения;
   кратко объясни решение (1 предложение). Если указанных часов явно мало для такой сложности,
   скажи об этом в "warning" и предложи более реалистичное число часов.
2. Для крупных заданий (нужно 8 и более часов или сложность 4-5) составь этапы выполнения:
   от 3 до 6 этапов по порядку, у каждого конкретное название, описание (2-3 предложения:
   что именно сделать и какой должен получиться результат) и часы.
   Сумма часов этапов должна равняться часам задания. Для остальных заданий этапы не нужны.
3. Составь расписание по дням, начиная с сегодняшней даты. В каждый день не больше {free_hours} часов.
   Каждое задание должно получить все свои часы до дедлайна, не сокращай их.
   Для крупных заданий указывай в поле "stage" название этапа, для остальных оставь пустую строку.
   Если времени не хватает, всё равно распредели как можно лучше и опиши проблему в поле "warning".
4. Дай 3-5 коротких практических советов именно по этим заданиям. Если видишь риск перегрузки,
   прямо предупреди об этом и предложи, как изменить расписание.

Ответь ТОЛЬКО JSON такого вида, на русском языке:
{{
  "analysis": [
    {{"title": "название задания как в списке", "priority": "Высокий", "urgent": true, "reason": "..."}}
  ],
  "stages": [
    {{"title": "название крупного задания", "steps": [
      {{"name": "название этапа", "description": "что сделать", "hours": 3.0}}
    ]}}
  ],
  "schedule": [
    {{"date": "YYYY-MM-DD", "items": [{{"title": "название задания", "stage": "название этапа или пустая строка", "hours": 2.0}}]}}
  ],
  "recommendations": ["совет 1", "совет 2"],
  "warning": "текст предупреждения или пустая строка"
}}"""


def friendly_error(text):
    """Переводит техническую ошибку в понятное сообщение."""
    low = text.lower()
    if "api-ключ" in low or "api key" in low or "api_key" in low or "permission_denied" in low:
        return "Проблема с API-ключом. Сообщите администратору приложения."
    if "429" in low or "resource_exhausted" in low:
        return "Превышен лимит запросов. Подождите немного и нажмите кнопку ещё раз."
    if "timeout" in low or "timed out" in low or "connect" in low:
        return "Нет связи с ИИ. Проверьте интернет и попробуйте ещё раз."
    if "503" in low or "unavailable" in low:
        return "Сервис ИИ сейчас перегружен. Попробуйте через несколько минут."
    if "неверном формате" in low:
        return "ИИ вернул некорректный ответ. Нажмите кнопку ещё раз."
    return "Что-то пошло не так. Попробуйте ещё раз позже."


def ask_gemini(tasks, free_hours, my_order):
    """Пробует основную модель, при сбое запасную. Возвращает (план, название модели)."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("API-ключ Gemini не найден в секретах приложения.")

    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=60000))
    prompt = build_prompt(tasks, free_hours, my_order)

    errors = []
    for model in [MODEL, BACKUP_MODEL]:
        try:
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.3),
            )
            return json.loads(response.text), model
        except json.JSONDecodeError:
            errors.append(model + ": ответ в неверном формате")
        except Exception as e:
            errors.append(model + ": " + str(e)[:150])
    raise RuntimeError(" | ".join(errors))


# ---------- Шапка ----------
st.title("🧠 StudyMind AI")
st.caption("Умный помощник студента: планирует учёбу и следит за дедлайнами · Команда MindCreators · АЖиОЗ 25-16")
if st.sidebar.button("Выйти"):
    st.session_state.auth = False
    st.rerun()
st.info("Как пользоваться: 1) добавьте задания; 2) укажите свободные часы; 3) нажмите «Создать учебный план».")
st.divider()

left, right = st.columns([1, 1.4], gap="large")

# ---------- Левая колонка: форма ----------
with left:
    st.subheader("➕ Добавить задание")
    with st.form("task_form", clear_on_submit=True):
        title = st.text_input("Название задания", placeholder="Например: Курсовая по базам данных")
        deadline = st.date_input("Дедлайн", value=date.today() + timedelta(days=7), min_value=date.today(),
                                 help="Последний день, когда нужно сдать задание")
        difficulty = st.select_slider(
            "Сложность", options=[1, 2, 3, 4, 5], value=3, format_func=lambda x: DIFFICULTY[x],
            help="Насколько трудным вам кажется задание"
        )
        hours = st.number_input("Примерно часов на выполнение", min_value=1, max_value=200, value=5,
                                help="Всего часов на всё задание, а не в день")
        submitted = st.form_submit_button("Добавить в список", use_container_width=True,
                                          help="Сохраняет задание в список справа")

    if submitted:
        if not title.strip():
            st.warning("Введите название задания.")
        else:
            st.session_state.tasks.append(
                {"title": title.strip(), "deadline": deadline, "difficulty": difficulty, "hours": hours}
            )
            st.session_state.plan = None
            st.rerun()

    st.subheader("⏰ Ваше время")
    free_hours = st.number_input("Сколько часов в день вы можете уделять учёбе?",
                                 min_value=1.0, max_value=16.0, value=3.0, step=0.5)

# ---------- Правая колонка: список и кнопка ----------
with right:
    st.subheader("📋 Мои задания")
    my_order = False
    if not st.session_state.tasks:
        st.info("Пока нет заданий. Добавьте первое через форму слева.")
    else:
        for i, t in enumerate(st.session_state.tasks):
            days_left = (t["deadline"] - date.today()).days
            date_str = t["deadline"].strftime("%d.%m.%Y")
            diff_str = DIFFICULTY[t["difficulty"]]
            caption = "📅 до " + date_str + " (осталось дней: " + str(days_left) + ")"
            caption += " · 🎯 " + diff_str
            caption += " · ⏱ " + str(t["hours"]) + " ч"
            c1, c2, c3 = st.columns([5, 1, 1])
            with c1:
                st.markdown("**" + str(i + 1) + ". " + t["title"] + "**")
                st.caption(caption)
            with c2:
                if st.button("⬆️", key="up_" + str(i), help="Поднять задание выше", disabled=i == 0):
                    tasks = st.session_state.tasks
                    tasks[i - 1], tasks[i] = tasks[i], tasks[i - 1]
                    st.session_state.plan = None
                    st.rerun()
            with c3:
                if st.button("🗑", key="del_" + str(i), help="Удалить задание"):
                    st.session_state.tasks.pop(i)
                    st.session_state.plan = None
                    st.rerun()
        total = sum(t["hours"] for t in st.session_state.tasks)
        st.markdown("**Всего часов работы: " + str(total) + "**")
        my_order = st.checkbox("Планировать в моём порядке",
                               help="Измените порядок стрелками ⬆️ и поставьте галочку")

    st.divider()
    if st.button("✨ Создать учебный план", type="primary", use_container_width=True,
                 help="ИИ расставит приоритеты и составит расписание"):
        if not st.session_state.tasks:
            st.warning("Сначала добавьте хотя бы одно задание.")
        else:
            with st.spinner("Gemini анализирует ваши задания..."):
                try:
                    plan_data, used = ask_gemini(st.session_state.tasks, free_hours, my_order)
                    st.session_state.plan = plan_data
                    st.session_state.model_used = used
                except Exception as e:
                    st.session_state.plan = None
                    st.error("❌ План не создан. " + friendly_error(str(e)))
                    with st.expander("Технические подробности"):
                        st.code(str(e)[:400])

# ---------- Результат ----------
plan = st.session_state.plan
if plan:
    st.divider()
    st.header("🤖 Результат анализа ИИ")
    st.caption("Анализ выполнен моделью Gemini: " + st.session_state.model_used)

    if plan.get("warning"):
        st.warning("⚠️ " + str(plan["warning"]))

    st.subheader("🎯 Приоритеты заданий")
    for a in plan.get("analysis", []):
        icon = PRIORITY_ICON.get(a.get("priority"), "⚪")
        urgent = " · 🚨 **срочно**" if a.get("urgent") else ""
        st.markdown(icon + " **" + str(a.get("title")) + "** — приоритет: " + str(a.get("priority")) + urgent)
        st.caption(str(a.get("reason", "")))

    if plan.get("stages"):
        st.subheader("🧩 Этапы выполнения крупных заданий")
        for st_task in plan["stages"]:
            steps = st_task.get("steps", [])
            task_total = sum(float(s.get("hours", 0)) for s in steps)
            header = str(st_task.get("title")) + " — всего " + format(task_total, "g") + " ч"
            with st.expander(header, expanded=True):
                for n, s in enumerate(steps, start=1):
                    st.markdown("**" + str(n) + ". " + str(s.get("name")) + "** — " + str(s.get("hours")) + " ч")
                    st.caption(str(s.get("description", "")))

    st.subheader("📆 Расписание по дням")
    for day in sorted(plan.get("schedule", []), key=lambda d: d.get("date", "")):
        try:
            label = datetime.strptime(day["date"], "%Y-%m-%d").strftime("%d.%m.%Y")
        except Exception:
            label = day.get("date", "?")
        day_total = sum(float(it.get("hours", 0)) for it in day.get("items", []))
        with st.expander(label + " — " + format(day_total, "g") + " ч", expanded=True):
            for it in day.get("items", []):
                line = "- " + str(it.get("title"))
                if it.get("stage"):
                    line += " (" + str(it.get("stage")) + ")"
                line += " — **" + str(it.get("hours")) + " ч**"
                st.markdown(line)
            if day_total > free_hours + 0.01:
                st.error("ИИ запланировал " + format(day_total, "g") + " ч, это больше ваших "
                         + format(free_hours, "g") + " ч в день.")

    if plan.get("recommendations"):
        st.subheader("💡 Рекомендации ИИ")
        for r in plan["recommendations"]:
            st.markdown("- " + str(r))
