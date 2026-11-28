"""每天抓農業部的交易行情，整理成 App 用的 data/prices.json。

資料來源（政府資料開放授權條款第 1 版）：
  農產品交易行情（蔬果）、漁產品交易行情、毛豬交易行情、家禽交易行情（白肉雞／雞蛋）

用法：
  python scripts/fetch_prices.py                  # 重抓最近 10 天
  python scripts/fetch_prices.py --backfill 1100  # 補齊過去 1100 天（第一次用）
"""
import argparse, datetime as dt, json, os, re, time, urllib.parse, urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
DAILY = os.path.join(DATA, 'daily')
TW = dt.timezone(dt.timedelta(hours=8))
HOSTS = ['https://data.moa.gov.tw', 'https://data.coa.gov.tw']
BASE = '/Service/OpenData/FromM/'
PAGE = 1000
DEADLINE = 0  # 補抓的時間上限（time.time()），到了就先存檔、下次再補
VARIANT = {}  # 每個來源試出可用的日期寫法後就記住，休市日不用每種寫法都再試一次
JIN = 0.6  # 1 台斤 = 0.6 公斤

SOURCES = {
    'farm': {'path': 'FarmTransData.aspx', 'fmts': ['dot', 'plain']},
    'fish': {'path': 'AquaticTransData.aspx', 'fmts': ['plain', 'dot']},
    'pig': {'path': 'AnimalTransData.aspx', 'fmts': ['plain', 'dot'], 'bulk': True},  # 毛豬 API 不理日期條件，改成整批抓再依交易日期分
}
POULTRY = 'PoultryTransBoiledChickenData.aspx'
REF_LABEL = {'pig': '毛豬拍賣價（活體）', 'broiler': '白肉雞產地價（活體）', 'egg': '雞蛋產地價'}
REGIONS = {
    'north': ['台北', '臺北', '三重', '板橋', '新北', '桃', '新竹', '宜蘭', '基隆', '頭城', '南方澳'],
    'central': ['台中', '臺中', '豐原', '永靖', '溪湖', '南投', '西螺', '彰化', '苗栗', '雲林', '二林', '埔里'],
    'south': ['嘉義', '台南', '臺南', '高雄', '鳳山', '屏東', '梓官', '東港', '林園', '興達', '前鎮'],
    'east': ['台東', '臺東', '花蓮', '成功', '新港'],
}
REGION_NAME = {'all': '全台', 'north': '北部', 'central': '中部', 'south': '南部', 'east': '東部'}


def region_of(market):
    market = str(market or '')
    for r, keys in REGIONS.items():
        if any(market.startswith(k) for k in keys):
            return r
    return None


def median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def num(x):
    try:
        v = float(str(x).replace(',', '').strip())
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def key_like(row, *must, avoid=()):
    """找出欄位名稱同時包含 must 各字串的欄位值（官方欄位名稱偶有改版）。"""
    for k, v in row.items():
        if all(m in k for m in must) and not any(a in k for a in avoid) and v not in (None, ''):
            return v
    return None


def pick(row, *names):
    for n in names:
        if row.get(n) not in (None, ''):
            return row[n]
    return None


def roc(d, fmt):
    y = d.year - 1911
    return f'{y}.{d.month:02d}.{d.day:02d}' if fmt == 'dot' else f'{y}{d.month:02d}{d.day:02d}'


def get_json(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'grocery-prices/1.1'})
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read().decode('utf-8-sig').strip()
            if not body:
                return []
            data = json.loads(body)
            if isinstance(data, dict):
                data = data.get('Data') or data.get('data') or []
            return data if isinstance(data, list) else []
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))


def paged(path, params, max_pages=50):
    last_err = None
    for host in HOSTS:
        rows, skip, first = [], 0, None
        try:
            for _ in range(max_pages):
                q = urllib.parse.urlencode({**params, '$top': PAGE, '$skip': skip})
                page = get_json(f'{host}{BASE}{path}?{q}')
                if not page:
                    break
                sig = json.dumps(page[0], ensure_ascii=False)
                if first == sig:  # 不支援分頁時會一直回傳同一頁
                    break
                first = first or sig
                rows += page
                if len(page) < PAGE:
                    break
                skip += PAGE
            return rows
        except Exception as e:
            last_err = e
    raise RuntimeError(f'{path} 抓取失敗：{last_err}')


def fetch_day(src, d):
    cfg = SOURCES[src]
    rows = []
    combos = [VARIANT[src]] if src in VARIANT else [(f, q) for f in cfg['fmts'] for q in (False, True)]
    for fmt, quoted in combos:
        day = roc(d, fmt)
        day = f'"{day}"' if quoted else day
        t0 = time.time()
        rows = paged(cfg['path'], {'StartDate': day, 'EndDate': day})
        dated = [date_of(r) for r in rows]
        if any(x == d for x in dated) and any(x is not None and x != d for x in dated):
            # 混了其他日期：這種寫法沒有真的照日期篩選，只留當天的，也不記住這種寫法
            print(f'  [{src}] {day} 回傳了其他日期的資料，已過濾', flush=True)
            return [r for r, x in zip(rows, dated) if x is None or x == d]
        if rows:
            if src not in VARIANT:
                VARIANT[src] = (fmt, quoted)
                print(f'  [{src}] 日期寫法：{day}，一天 {len(rows)} 筆、{time.time() - t0:.1f} 秒', flush=True)
            return rows
    return rows


# ---------- 品名對應 ----------
def load_map():
    with open(os.path.join(ROOT, 'scripts', 'items_map.json'), encoding='utf-8') as f:
        items = json.load(f)
    farm_spec = [(p, it['id']) for it in items for p in it.get('match', []) if '-' in p]
    farm_base = {}
    for it in items:
        for p in it.get('match', []):
            if '-' not in p:
                farm_base.setdefault(p, it['id'])
    fish = [(p, it['id']) for it in items for p in it.get('fish', [])]
    fish.sort(key=lambda x: -len(x[0]))
    return farm_spec, farm_base, fish


def match_farm(name, spec, base):
    for p, iid in spec:
        if name.startswith(p):
            return iid
    return base.get(name.split('-')[0].strip())


def match_fish(name, fish):
    for p, iid in fish:
        if name.startswith(p):
            return iid
    return None


def add(acc, key, price, qty):
    acc[key][0] += price * qty
    acc[key][1] += qty


def agg_farm(rows, m):
    spec, base, _ = m
    raw, reg = defaultdict(lambda: [0.0, 0.0]), defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        name = str(pick(r, '作物名稱', 'CropName') or '').strip()
        qty = num(pick(r, '交易量', 'Trans_Quantity'))
        price = num(pick(r, '中價', 'Middle_Price')) or num(pick(r, '平均價', 'Avg_Price'))
        if not name or not qty or not price or qty <= 0 or price <= 0:
            continue
        add(raw, name, price, qty)
        iid = match_farm(name, spec, base)
        rg = region_of(pick(r, '市場名稱', 'MarketName'))
        if iid and rg:
            add(reg, f'{iid}@{rg}', price, qty)
    return raw, reg


def agg_fish(rows, m):
    fish = m[2]
    raw, reg = defaultdict(lambda: [0.0, 0.0]), defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        name = str(pick(r, '魚貨名稱', 'FishName') or '').strip()
        qty = num(pick(r, '交易量', 'TradeVolumn'))
        price = num(pick(r, '中價', 'MiddlePrice')) or num(pick(r, '平均價', 'AveragePrice'))
        if not name or not qty or not price or qty <= 0 or price <= 0:
            continue
        add(raw, name, price, qty)
        iid = match_fish(name, fish)
        rg = region_of(pick(r, '市場名稱', 'MarketName'))
        if iid and rg:
            add(reg, f'{iid}@{rg}', price, qty)
    return raw, reg


def agg_pig(rows, m):
    acc = defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        heads = num(key_like(r, '成交頭數', '總數')) or num(key_like(r, '成交總數', '頭數'))
        price = num(key_like(r, '成交頭數', '平均價格')) or num(key_like(r, '成交總數', '平均價格'))
        if heads and price and heads > 0 and price > 0:
            add(acc, 'pig', price, heads)
    return {}, acc


AGG = {'farm': agg_farm, 'fish': agg_fish, 'pig': agg_pig}


# ---------- 存檔 ----------
def path_of(src, ym):
    return os.path.join(DAILY, src, f'{ym}.json')


def load_year(src, y):
    p = path_of(src, y)
    if os.path.exists(p):
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    return {}


def save_year(src, y, obj):
    os.makedirs(os.path.dirname(path_of(src, y)), exist_ok=True)
    with open(path_of(src, y), 'w', encoding='utf-8') as f:
        json.dump(dict(sorted(obj.items())), f, ensure_ascii=False, separators=(',', ':'))


def ym(d):
    return d.isoformat()[:7]


def collect(src, days, only_missing, m, workers=6, deadline=0):
    today = dt.datetime.now(TW).date()
    dates = [today - dt.timedelta(days=i) for i in range(days)]
    years = {ym(d): load_year(src, ym(d)) for d in dates}
    if only_missing:
        dates = [d for d in dates if d.isoformat() not in years[ym(d)]]
    if not dates:
        return
    print(f'[{src}] 要抓 {len(dates)} 天', flush=True)
    done, failed, skipped = 0, 0, 0

    def work(d):
        if deadline and time.time() > deadline:
            return d, None, 'skip'
        try:
            return d, fetch_day(src, d), None
        except Exception as e:
            return d, None, e

    with ThreadPoolExecutor(workers) as ex:
        for d, rows, err in ex.map(work, dates):
            done += 1
            if err == 'skip':
                skipped += 1
                continue
            if err:
                failed += 1
                print(f'  {d} 失敗：{err}', flush=True)
                continue
            raw, reg = AGG[src](rows, m)
            # r：每個市場品名的全台價格；g：已對應品項的地區價格、毛豬。休市日存空物件，下次就不用再抓
            years[ym(d)][d.isoformat()] = {'r': pack(raw), 'g': pack(reg)}
            if done % 60 == 0:
                print(f'  [{src}] {done}/{len(dates)}', flush=True)
                for y, obj in years.items():
                    save_year(src, y, obj)
    for y, obj in years.items():
        save_year(src, y, obj)
    if skipped:
        print(f'  [{src}] 時間到，還有 {skipped} 天沒抓；已抓的都存好了，下一次執行（包括每天的自動更新）會接著補', flush=True)
    if failed and failed == len(dates) - skipped:
        raise RuntimeError(f'[{src}] 全部抓取失敗，請看上面的錯誤訊息')


def parse_date(s):
    s = str(s).strip()
    if s.isdigit():  # 890210、1151127（民國）或 20261127
        if len(s) == 6:
            y, mo, d = int(s[:2]), int(s[2:4]), int(s[4:])
        elif len(s) == 7:
            y, mo, d = int(s[:3]), int(s[3:5]), int(s[5:])
        elif len(s) == 8:
            y, mo, d = int(s[:4]), int(s[4:6]), int(s[6:])
        else:
            return None
    else:
        m = re.match(r'^(\d{2,4})[/.\-](\d{1,2})[/.\-](\d{1,2})', s)
        if not m:
            return None
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if y < 1911:
        y += 1911
    try:
        return dt.date(y, mo, d)
    except ValueError:
        return None


def date_of(r):
    return parse_date(key_like(r, '交易日期') or key_like(r, 'TransDate') or key_like(r, '日期', avoid=('農曆',)) or '')


def pack(acc):
    return {k: [round(s / q, 1), round(q)] for k, (s, q) in acc.items() if q > 0}


def collect_bulk(src, days, m, deadline=0, max_pages=600):
    """整批分頁抓，依每筆的交易日期分天存。給不支援日期條件的 API（毛豬）用。
    資料由新到舊排時，翻過要的日期範圍就停；由舊到新排時會整批翻完。範圍內的天數一律重算覆蓋。"""
    path = SOURCES[src]['path']
    today = dt.datetime.now(TW).date()
    cutoff = today - dt.timedelta(days=days - 1)
    t0 = time.time()
    by_day, seen_min, seen_max = defaultdict(list), None, None
    pages, total, old_pages, complete, first = 0, 0, 0, False, None
    host = None
    for h in HOSTS:  # 第一頁能抓到的主機就用它
        try:
            get_json(f'{h}{BASE}{path}?' + urllib.parse.urlencode({'$top': 1, '$skip': 0}))
            host = h
            break
        except Exception as e:
            last = e
    if not host:
        raise RuntimeError(f'{path} 連不上：{last}')
    print(f'[{src}] 整批抓 {cutoff} 之後的資料', flush=True)
    while pages < max_pages:
        if deadline and time.time() > deadline:
            break
        page = get_json(f'{host}{BASE}{path}?' + urllib.parse.urlencode({'$top': PAGE, '$skip': pages * PAGE}))
        if not page:
            complete = True
            break
        sig = json.dumps(page[0], ensure_ascii=False)
        if sig == first:  # 不支援分頁，一直回同一頁
            complete = True
            break
        first = first or sig
        pages += 1
        total += len(page)
        newest = None
        for r in page:
            d = date_of(r)
            if not d:
                continue
            seen_min = d if seen_min is None or d < seen_min else seen_min
            seen_max = d if seen_max is None or d > seen_max else seen_max
            newest = d if newest is None or d > newest else newest
            if cutoff <= d <= today:
                by_day[d].append(r)
        if pages % 20 == 0:
            print(f'  [{src}] 第 {pages} 頁，{seen_min}～{seen_max}', flush=True)
        if newest is not None and newest < cutoff and seen_max is not None and seen_max >= cutoff:
            old_pages += 1
            if old_pages >= 2:  # 由新到舊排，而且已經翻過要的範圍（由舊到新排時不會進來）
                complete = True
                break
        else:
            old_pages = 0
        if len(page) < PAGE:
            complete = True
            break
    if seen_min is None:
        if not complete and total == 0:
            print(f'  [{src}] 時間到，這次沒抓，下次再補', flush=True)
            return
        raise RuntimeError(f'[{src}] 抓到 {total} 筆，但讀不到交易日期')
    years, n_days, n_closed = {}, 0, 0
    d = today
    while d >= cutoff:
        y = ym(d)
        if y not in years:
            years[y] = load_year(src, y)
        if d in by_day:
            raw, reg = AGG[src](by_day[d], m)
            years[y][d.isoformat()] = {'r': pack(raw), 'g': pack(reg)}
            n_days += 1
        elif complete or seen_min <= d <= seen_max:
            years[y][d.isoformat()] = {'r': {}, 'g': {}}  # 休市
            n_closed += 1
        d -= dt.timedelta(days=1)
    for y, obj in years.items():
        save_year(src, y, obj)
    note = '' if complete else '（時間到先存，下次接著翻）'
    print(f'  [{src}] {pages} 頁、{total} 筆、{time.time() - t0:.0f} 秒；有交易 {n_days} 天、休市 {n_closed} 天{note}', flush=True)


def collect_poultry(pages):
    """家禽行情一天一筆，直接抓最新的幾頁。單位元/台斤，換成元/公斤存。"""
    rows = paged(POULTRY, {}, max_pages=pages)
    years = defaultdict(dict)
    for r in rows:
        d = parse_date(key_like(r, '日期', avoid=('農曆',)) or '')
        if not d:
            continue
        rec = {}
        broiler = num(key_like(r, '白肉雞', '2.0')) or num(key_like(r, '白肉雞', avoid=('門市',)))
        egg = num(key_like(r, '雞蛋', '產地'))
        if broiler and broiler > 0:
            rec['broiler'] = [round(broiler / JIN, 1), 0]
        if egg and egg > 0:
            rec['egg'] = [round(egg / JIN, 1), 0]
        if rec:
            years[ym(d)][d.isoformat()] = {'r': {}, 'g': rec}
    for y, obj in years.items():
        old = load_year('poultry', y)
        old.update(obj)
        save_year('poultry', y, old)
    print(f'[poultry] {len(rows)} 筆', flush=True)


# ---------- 整理成 App 用的格式 ----------
def load_days(m, unmatched):
    spec, base, fish = m
    days = defaultdict(dict)
    cut = (dt.datetime.now(TW).date() - dt.timedelta(days=30)).isoformat()
    if os.path.isdir(DAILY):
        for src in os.listdir(DAILY):
            sd = os.path.join(DAILY, src)
            if not os.path.isdir(sd):
                continue
            for fn in os.listdir(sd):
                if not fn.endswith('.json'):
                    continue
                with open(os.path.join(sd, fn), encoding='utf-8') as f:
                    for d, v in json.load(f).items():
                        acc = defaultdict(lambda: [0.0, 0.0])
                        for name, (p, q) in (v.get('r') or {}).items():
                            iid = match_farm(name, spec, base) if src == 'farm' else match_fish(name, fish)
                            if iid:
                                add(acc, iid, p, q)
                            elif d >= cut:
                                unmatched[('蔬果:' + name.split('-')[0]) if src == 'farm' else ('漁產:' + name)] += q
                        days[d].update({k: [round(s / q, 1), round(q)] for k, (s, q) in acc.items() if q > 0})
                        days[d].update(v.get('g') or {})
    series = defaultdict(list)
    for d in sorted(days):
        for k, (p, v) in days[d].items():
            series[k].append((d, p, v))
    return days, series


def build(days, series, region='all'):
    with open(os.path.join(ROOT, 'scripts', 'items_map.json'), encoding='utf-8') as f:
        items = json.load(f)
    trading = sorted(d for d, v in days.items() if any(k not in ('pig', 'broiler', 'egg') for k in v))
    latest = dt.date.fromisoformat(trading[-1]) if trading else None
    out = {'updated': dt.datetime.now(TW).isoformat(timespec='minutes'), 'latest': latest.isoformat() if latest else None,
           'region': region, 'regionName': REGION_NAME[region],
           'source': '農業部 農產品／漁產品／毛豬／家禽交易行情（政府資料開放授權條款第1版）', 'items': {}, 'missing': []}
    if not series:
        return out
    for it in items:
        key = it.get('ref') or it['id']
        s = None
        if region != 'all' and not it.get('ref'):
            rs = series.get(f'{key}@{region}')
            # 地區資料太少時退回全台
            if rs and len(rs) >= 200 and (dt.datetime.now(TW).date() - dt.date.fromisoformat(rs[-1][0])).days <= 10:
                s = rs
        s = s or series.get(key)
        if not s:
            if it.get('match') or it.get('fish') or it.get('ref'):
                out['missing'].append(it['id'])
            continue
        end = dt.date.fromisoformat(s[-1][0])
        if (dt.datetime.now(TW).date() - end).days > 10:
            out['missing'].append(it['id'])
            continue  # 太久沒交易就不顯示
        recent = [x for x in s if (end - dt.date.fromisoformat(x[0])).days <= 45][-30:]
        last = recent[-1]
        last5 = [x for x in recent if (end - dt.date.fromisoformat(x[0])).days <= 10][-5:]
        p_now = sum(x[1] for x in last5) / len(last5)
        v_now = sum(x[2] for x in last5) / len(last5)
        hist = defaultdict(list)
        for d, p, v in s:
            y, mth = int(d[:4]), int(d[5:7])
            if end.year - 3 <= y <= end.year - 1:
                hist[mth].append((p, v))

        def avg(mth, i):
            # 用中位數，颱風、寒害的極端價格不會把基準拉偏
            xs = hist.get(mth) or []
            vals = [x[i] for x in xs if x[i]]
            return round(median(vals), 1) if len(vals) >= 10 else None
        m3 = [avg(mth, 0) for mth in range(1, 13)]
        base_p, base_v = avg(end.month, 0), avg(end.month, 1)
        r = round(p_now / base_p, 3) if base_p else None
        vr = round(v_now / base_v, 3) if base_v and v_now else None
        # 月平均，畫一年、三年的走勢
        mon = defaultdict(list)
        for d, p, v in s:
            mon[d[:7]].append(p)
        cutoff = f'{end.year - 3}-{end.month:02d}'
        mo = [[k, round(sum(v) / len(v), 1)] for k, v in sorted(mon.items()) if k > cutoff]
        # 和約 30 天前比
        old = [x for x in s if 25 <= (end - dt.date.fromisoformat(x[0])).days <= 35]
        chg = round(p_now / (sum(x[1] for x in old) / len(old)) - 1, 3) if old else None
        rec = {'rg': region if s is not series.get(key) else 'all', 'd': last[0], 'p': last[1], 'p5': round(p_now, 1), 'chg': chg, 'm3': m3, 'mo': mo, 's': [[x[0], x[1]] for x in recent]}
        if it.get('ref'):
            rec.update({'kind': 'ref', 'ref': REF_LABEL[it['ref']]})
        else:
            lv = None if r is None else (1 if r < 0.8 else 2 if r < 1.0 else 3 if r <= 1.2 else 4)
            rec.update({'kind': 'market', 'v': last[2], 'r': r, 'vr': vr, 'lv': lv})
        out['items'][it['id']] = rec
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=10)
    ap.add_argument('--backfill', type=int, default=0)
    ap.add_argument('--budget', type=int, default=0, help='補抓最多跑幾分鐘（0＝不限）')
    a = ap.parse_args()
    global DEADLINE
    if a.backfill and a.budget:
        DEADLINE = time.time() + a.budget * 60
    m = load_map()
    unmatched = Counter()
    errors = []
    for src in SOURCES:
        try:
            if SOURCES[src].get('bulk'):
                collect_bulk(src, max(a.backfill, a.days), m, deadline=DEADLINE)
                continue
            if a.backfill:
                collect(src, a.backfill, True, m, deadline=DEADLINE)
            collect(src, a.days, False, m)
        except Exception as e:  # 一個來源壞掉，其他照常更新
            errors.append(f'{src}: {e}')
            print(f'!! {src} 失敗：{e}', flush=True)
    try:
        collect_poultry(6 if a.backfill else 1)
    except Exception as e:
        errors.append(f'poultry: {e}')
        print(f'!! poultry 失敗：{e}', flush=True)
    days, series = load_days(m, unmatched)
    os.makedirs(DATA, exist_ok=True)
    for region in REGION_NAME:
        out = build(days, series, region)
        out['errors'] = errors
        name = 'prices.json' if region == 'all' else f'prices-{region}.json'
        with open(os.path.join(DATA, name), 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, separators=(',', ':'))
    out = build(days, series, 'all')
    if unmatched:
        with open(os.path.join(DATA, 'unmatched.json'), 'w', encoding='utf-8') as f:
            json.dump(unmatched.most_common(200), f, ensure_ascii=False, indent=0)
    print(f"完成：最新行情 {out['latest']}，{len(out['items'])} 個品項", flush=True)
    if len(errors) == len(SOURCES) + 1:
        raise SystemExit('所有來源都失敗')


if __name__ == '__main__':
    main()
