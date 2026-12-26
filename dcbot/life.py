"""從已收存的私人生活訊息辨識明確事件。"""

from datetime import date, datetime
import re
import unicodedata

from .rules import Event, decode_rule, history, save_event, status


NUMBER = r"([0-9]{1,3}(?:,[0-9]{3}){1,2}|[0-9]{1,9})"
DISTANCE = NUMBER + r"(?:公里|km)?"
ALIASES = {
  "輪胎對調": ("對調", "對調輪胎"),
  "更換輪胎": ("換胎", "換輪胎", "換四條輪胎"),
}


def normalize(text):
  text = unicodedata.normalize("NFKC", text).lower()
  # 「140 500」可能是兩個讀數，保留分隔以免誤當成 140500。
  text = re.sub(r"(?<=\d)\s+(?=\d)", " ", text)
  return re.sub(r"(?<!\d)\s+|\s+(?!\d)", "", text)


def amount(match):
  return int(match[1].replace(",", ""))


def recognize(text, rules):
  """傳回事件、數值模式、欄位、讀數。只接受完整陳述。"""
  actions = {}
  fields = set()
  distance = False
  for name, rule in rules.items():
    for action in (name, *rule.resets):
      actions[action] = name
    for c in rule.conditions:
      if c.anchor:
        actions[c.anchor] = name
      if c.field:
        fields.add(c.field)
      if c.kind == "delta" or c.field == "里程":
        distance = True
  if distance or "驗車" in actions:
    if m := re.fullmatch(r"(?:總里程|里程)" + DISTANCE, text):
      return "里程回報", "total", "里程", amount(m)
    if m := re.fullmatch(r"(?:這個月|本月|今天)?(?:又跑了|新增里程|多跑了)" + DISTANCE, text):
      return "里程回報", "add", "里程", amount(m)
  for field in fields - {"里程"}:
    label = r"剩(?:餘)?" if field == "剩餘" else re.escape(normalize(field))
    if m := re.fullmatch(label + NUMBER + r"(?:包|瓶|件|個)?", text):
      return "數量回報", "total", field, amount(m)
  for action, name in actions.items():
    labels = [normalize(action), *ALIASES.get(action, ())]
    if action.startswith("更換"):
      labels.append("換" + normalize(action[2:]))
    label = "(?:" + "|".join(map(re.escape, labels)) + ")"
    delta = any(c.kind == "delta" for c in rules[name].conditions)
    if delta and (m := re.fullmatch("從上次" + label + "後(?:跑了|累計)" + DISTANCE, text)):
      return name, "since", "里程", amount(m)
    done = r"(?:已完成|已|完成)?" + label + r"(?:完成|完畢)?"
    if distance or action == "驗車":
      m = re.fullmatch(done + r"[,、:]?(?:總里程|里程)?" + DISTANCE, text)
      if m:
        return action, "total", "里程", amount(m)
    if re.fullmatch(done, text):
      if delta or action in ("驗車", "里程"):
        return action, "missing", "里程", None
      return action, "done", "", None


def resolve(text, groups):
  for subject in groups:
    for verb in ("更換", "換", "清洗"):
      prefix = verb + normalize(subject)
      if text.startswith(prefix):
        text = normalize(subject) + verb + text[len(prefix):]
        break
  explicit = [s for s in groups if text.startswith(normalize(s))]
  choices = explicit or list(groups)
  matches = []
  for subject in choices:
    body = text[len(normalize(subject)):] if explicit else text
    parsed = recognize(body.removeprefix("今天"), groups[subject])
    if parsed:
      matches.append((subject, parsed))
  if len(matches) > 1:
    raise ValueError("請在事件前指定對象，例如「甲車 保養 140000公里」。")
  if matches:
    return matches[0]
  keywords = {"里程", "跑了", "公里", "對調", "換胎"}
  for subject in choices:
    for name, rule in groups[subject].items():
      keywords.update(normalize(a) for a in (name, *rule.resets))
      keywords.update(normalize(c.field) for c in rule.conditions if c.field)
  if groups and any(k in text for k in keywords) and re.search(r"\d", text):
    raise ValueError("請確認對象、日期和數字，每次只回報一項，例如「汽車 保養 140000公里」。")


def reading(events, day, rules, action, mode, value):
  prior = [e for e in events if e.day <= day and "里程" in e.readings]
  later = next((e for e in events if e.day > day and "里程" in e.readings), None)
  if mode == "missing":
    raise ValueError("請補上當時的儀表總里程，連同對象和事件重新輸入。")
  if mode == "since":
    anchors = (action, *rules[action].resets)
    base = next((e for e in reversed(prior) if e.action in anchors), None)
    if not base:
      raise ValueError(f"請先補登上次{action}的日期與總里程，再回報累計量。")
    value += base.readings["里程"]
  if mode == "add":
    if not prior:
      raise ValueError("缺少前次里程，請直接回報目前總里程。")
    value += prior[-1].readings["里程"]
  if ((prior and value < prior[-1].readings["里程"]) or
      (later and value > later.readings["里程"])):
    raise ValueError("里程與前後讀數不符，請核對總里程。若為舊記錄，請用「補登 YYYY-MM-DD 對象 事件 總里程」。")
  return value


def definitions(db):
  groups = {}
  # 暫停時仍收存事件，啟用後才能依最新讀數重算。
  for subject, name, definition in db.execute("SELECT subject,name,definition FROM life_rule"):
    groups.setdefault(subject, {})[name] = decode_rule(definition)
  return groups


def parse_event(content, today, groups):
  text = normalize(content).rstrip("。").removeprefix("今天")
  day = today
  if text.startswith("補登"):
    try:
      day = date.fromisoformat(text[2:12])
      if day > today:
        raise ValueError
    except ValueError:
      raise ValueError("請用「補登 YYYY-MM-DD 對象 事件」，日期不可在未來。") from None
    text = text[12:]
  return day, resolve(text, groups)


def recalculate(db, subject, rules, timezone, start, edited_id=None):
  """重算受影響的相對讀數。已確認的絕對讀數及按鈕記錄不重新解析。"""
  events = history(db, subject, date.max)
  relative = {}
  limits = {}
  ceiling = None
  for event in reversed(events):
    if (event.day, event.record_id) < start:
      break
    limits[event.record_id] = ceiling
    if event.action == "里程回報":
      content, created = db.execute("SELECT content,created_utc FROM record WHERE id=?",
                                    (event.record_id,)).fetchone()
      day = datetime.fromisoformat(created).astimezone(timezone).date()
      try:
        _, parsed = parse_event(content, day, {subject: rules})
      except ValueError:
        parsed = None
      if parsed and parsed[1][1] in ("since", "add"):
        relative[event.record_id] = parsed[1]
        continue
    if "里程" in event.readings and event.record_id != edited_id:
      ceiling = event.readings["里程"]

  prior = []
  skipped = []
  for event in events:
    key = event.record_id
    if key in relative or key == edited_id and "里程" in event.readings:
      try:
        km = event.readings["里程"]
        if key in relative:
          action, mode, _, value = relative[key]
          km = reading(prior, event.day, rules, action, mode, value)
        if limits[key] is not None and km > limits[key]:
          raise ValueError("超過後續已確認的總里程")
      except ValueError:
        # 原文保留，避免沿用失去基準或與前後讀數衝突的結果。
        db.execute("DELETE FROM life_event WHERE record_id=?", (key,))
        skipped.append(key)
        continue
      event = Event(key, event.day, event.action, {"里程": km})
      save_event(db, subject, event)
    prior.append(event)
  return skipped


def revise(db, number, content, created, timezone):
  old = db.execute("SELECT subject,day FROM life_event WHERE record_id=?", (number,)).fetchone()
  groups = definitions(db)
  affected = {}
  if old:
    affected[old["subject"]] = (date.fromisoformat(old["day"]), number)
    db.execute("DELETE FROM life_event WHERE record_id=?", (number,))
  today = datetime.fromisoformat(created).astimezone(timezone).date()
  warning = ""
  try:
    day, parsed = parse_event(content, today, groups)
    if parsed:
      subject, (action, mode, field, value) = parsed
      if field == "里程":
        prior = [e for e in history(db, subject, day) if (e.day, e.record_id) < (day, number)]
        value = reading(prior, day, groups[subject], action, mode, value)
        if mode in ("since", "add"):
          action = "里程回報"
      save_event(db, subject, Event(number, day, action, {field: value} if field else {}))
      affected[subject] = min(affected.get(subject, (day, number)), (day, number))
  except ValueError as error:
    warning = f"新內容未計入進度。{error}"
  for subject, start in affected.items():
    skipped = recalculate(db, subject, groups.get(subject, {}), timezone, start, number)
    if skipped:
      warning += " 以下記錄需補報總里程：" + "、".join(map(str, skipped))
  return warning


def capture(records, source, number, timezone):
  with records._session(source, write=True) as (db, route):
    if route.name != "生活":
      return
    row = db.execute("""
      SELECT content,created_utc FROM record WHERE id=? AND channel_id=? AND author_id=?
      AND source_state='active' AND NOT EXISTS(SELECT 1 FROM life_event WHERE record_id=record.id)
    """, (number, str(source.channel_id), str(source.user_id))).fetchone()
    if not row:
      return
    groups = definitions(db)
    if not groups:
      return
    today = datetime.fromisoformat(row["created_utc"]).astimezone(timezone).date()
    try:
      day, match = parse_event(row["content"], today, groups)
      if not match:
        return
      subject, (action, mode, field, value) = match
      if field == "里程":
        value = reading(history(db, subject, today), day, groups[subject], action, mode, value)
        if mode in ("since", "add"):
          action = "里程回報"
    except ValueError as error:
      return f"原文 #{number} 已保存，進度未變。{error}"
    save_event(db, subject, Event(number, day, action, {field: value} if field else {}))
    if day == today and action in groups[subject] and groups[subject][action].daily:
      db.execute("""UPDATE life_notice SET snooze=NULL WHERE rule_id=(
                      SELECT id FROM life_rule WHERE subject=? AND name=?
                    ) AND snooze IS NOT NULL""", (subject, action))
    results = status(db, subject, today)
    lines = [f"已記錄 #{number} {subject}／{action} {day}"]
    if field:
      lines.append(f"{field} {value:,}" + (" 公里" if field == "里程" else ""))
    for name, result in results.items():
      for c, progress in zip(groups[subject][name].conditions, result.progress):
        if groups[subject][name].daily:
          if progress.source and day == today and name == action:
            lines.append(f"今天已完成，下次 {progress.target}。")
        elif c.kind == "delta" and progress.missing:
          lines.append(f"請補登上次{name}的日期和總里程。")
        elif c.kind == "delta":
          lines.append(f"{name}目標 {progress.target:,} 公里")
        elif isinstance(progress.target, date):
          lines.append(f"{name}目標 {progress.target}")
    return "\n".join(lines)
