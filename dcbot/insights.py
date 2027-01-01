"""本機知識回顧及共現圖。"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from io import BytesIO
from itertools import combinations
from math import cos, sin, pi, hypot, log2

from .knowledge import window
from .routing import Purpose


def review(db, start, end, now):
  first = datetime.combine(start,datetime.min.time(),now.tzinfo).timestamp()
  last = min(now.timestamp()+1,datetime.combine(end+timedelta(days=1),datetime.min.time(),now.tzinfo).timestamp())
  bounds = first,last
  items = db.execute("""SELECT id,category FROM record WHERE category IN ('想法','學習')
    AND source_state!='pending' AND unixepoch(created_utc)>=? AND unixepoch(created_utc)<?
    ORDER BY id DESC""", bounds).fetchall()
  counts = Counter(x[1] for x in items)
  discussions = db.execute("""SELECT count(*) FROM discussion WHERE unixepoch(created_utc)>=?
    AND unixepoch(created_utc)<?""", bounds).fetchone()[0]
  done = db.execute("SELECT count(*) FROM study_review WHERE reviewed_at>=? AND reviewed_at<?",
                    bounds).fetchone()[0]
  tags = list(db.execute("""SELECT t.name,count(*),unixepoch(t.first_used_at) FROM tag_event e
    JOIN tag t ON t.id=e.tag_id WHERE action='add' AND unixepoch(e.created_utc)>=?
    AND unixepoch(e.created_utc)<? GROUP BY t.id ORDER BY 2 DESC,t.name""", bounds))
  if not (items or discussions or done or tags):
    return []
  fresh = [t for t,n,d in tags if d and first<=d<last]
  previous = dict(db.execute("""SELECT t.name,count(*) FROM tag_event e JOIN tag t ON t.id=e.tag_id
    WHERE action='add' AND unixepoch(e.created_utc)>=? AND unixepoch(e.created_utc)<? GROUP BY t.id""",
    (first-(last-first),first)))
  growing = sorted(((n-previous.get(t,0),t) for t,n,_ in tags if n>previous.get(t,0)),reverse=True)
  pending = [f"#{n}" for n,_ in items if not db.execute(
    "SELECT 1 FROM record_tag WHERE record_id=?", (n,)).fetchone()]
  return ["\n**知識回顧**",f"想法 {counts['想法']}｜學習 {counts['學習']}｜討論 {discussions}｜完成複習 {done}",
          f"首次採用 {len(fresh)}｜"+("、".join(fresh[:5]) or "無"),
          "熱門｜"+("、".join(f"{t} · {n}" for t,n,_ in tags[:5]) or "無"),
          "新興｜"+("、".join(f"{t} +{delta}" for delta,t in growing[:5]) or "無"),
          "待回顧（未標籤）｜"+("、".join(pending[:5]) or "無")]


def graph(records, source, text, now):
  args = text.split()[1:]
  cat = next((x for x in args if x in ("想法","學習","工作","生活","收藏")), None)
  channel = next((str(n) for n,r in records.router.by_id.items() if r.name==cat),None)
  focus = " ".join(x for x in args if x not in (cat,"本週","本月","今年","全部")).casefold()
  groups = defaultdict(list)
  scores, colors = {}, defaultdict(Counter)
  with records._session(source) as (db, route):
    if route.purpose!=Purpose.SEARCH:
      return
    for n,name,count,c in db.execute("""SELECT r.id,t.name,t.click_count,r.channel_id FROM record r
        JOIN record_tag x ON x.record_id=r.id JOIN tag t ON t.name=x.tag
        WHERE r.source_state!='pending' AND (? IS NULL OR r.channel_id=?)
        AND julianday(r.created_utc)>=coalesce(julianday(?),0) AND julianday(r.created_utc)<=julianday(?)
        AND r.author_id=?""", (channel,channel,window(now,args),now.isoformat(),str(source.user_id))):
      groups[n].append(name)
      scores[name] = count
      route = records.router.by_id.get(int(c))
      colors[name][route.name if route else "其他"] += 1
  groups = [g for g in groups.values() if not focus or focus in {t.casefold() for t in g}]
  nodes = sorted({t for g in groups for t in g},key=lambda t:(t.casefold()!=focus,-scores[t],t))[:25]
  if not nodes:
    return
  edges = Counter(pair for g in groups for pair in combinations(sorted(set(g)&set(nodes)),2))
  return draw(nodes, scores, edges, colors)


def graph_fonts():
  from PIL import ImageFont
  try:
    return ImageFont.truetype("msjh.ttc",24),ImageFont.truetype("msjhbd.ttc",40)
  except OSError:
    folder = "/usr/share/fonts/opentype/noto/NotoSansCJK-"
    return (ImageFont.truetype(folder+"Regular.ttc",24,index=3),
            ImageFont.truetype(folder+"Bold.ttc",40,index=3))


def draw(nodes, scores, edges, colors):
  from PIL import Image, ImageDraw
  image = Image.new("RGB",(1800,1450),"#101c30")
  pen = ImageDraw.Draw(image)
  font,title = graph_fonts()
  palette = {"想法":"#62debc","學習":"#83baff","生活":"#ffbd77","工作":"#cfabff","收藏":"#fa98be","其他":"#bac6d8"}
  pen.text((60,36),"知識圖譜",font=title)
  pen.text((310,52),"圓越大，選取越多    ·    線越粗、距離越近，共同記錄越多",font=font)
  for i,(name,color) in enumerate(palette.items()):
    pen.text((80+i*265,1355),"● "+name,fill=color,font=font)
  # 先用彈簧佈局，再貼齊未使用的格點，避免節點標籤重疊。
  pos = {t:(cos(i*2*pi/len(nodes)),sin(i*2*pi/len(nodes))) for i,t in enumerate(nodes)}
  for _ in range(80):
    delta = {t:[0.,0.] for t in nodes}
    for a,b in combinations(sorted(nodes),2):
      x,y = (v-w for v,w in zip(pos[a],pos[b]))
      d = max(.01,hypot(x,y))
      strength = .018/d**2-.012*log2(1+edges[a,b])
      for j,v in enumerate((x,y)):
        delta[a][j] += strength*v
        delta[b][j] -= strength*v
    pos = {a:tuple(.985*x+max(-.1,min(.1,v)) for x,v in zip(pos[a],delta[a])) for a in nodes}
  slots = [(x,y) for x in range(-2,3) for y in range(-2,3)]
  for t,(x,y) in pos.items():
    p = min(slots,key=lambda s:hypot(x-s[0],y-s[1]))
    slots.remove(p)
    pos[t] = (900+345*p[0],655+235*p[1])
  for (a,b),weight in edges.items():
    pen.line([pos[a],pos[b]],fill="#496285",width=min(18,1+2*weight))
  for t,(x,y) in pos.items():
    radius = min(53,20+int(log2(1+scores[t])*5))
    color = palette.get(colors[t].most_common(1)[0][0],palette["其他"])
    pen.ellipse((x-radius,y-radius,x+radius,y+radius),fill=color)
    pen.text((x,y),str(scores[t]),font=font,anchor="mm",fill="#101c30")
    for j in range(0,len(t),12):
      pen.text((x,y+70+26*(j//12)),t[j:j+12],font=font,anchor="mm",stroke_width=3,stroke_fill="#101c30")
  output = BytesIO()
  image.save(output,format="PNG")
  output.seek(0)
  return output
