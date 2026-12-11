"""柜台样框配对 · 框选 · 独立影像冲印店画框配幅推荐。

每张新客单只在柜台上摆两只样框，而且两只必须「当场只比得清一件事」：

* ``color`` —— 同价、异色：问客人在这个价位更喜欢黑框还是原木色。
* ``price`` —— 同色、异档：问客人肯不肯为这种颜色多花一档价钱。

柜台只有两个位置，所以每单只问一个问题。为了让四款在售框都有上台机会，
推荐按「已摆次数」均衡：先让露面最少的两款组合，再让两类问题轮换。100 张同样
照片的新客单跑下来，每款大约各上台 50 次、两类问题各约 50 次。

摆上台的一刻把两只框的当时报价冻结在 ``sample_pairings``。客人隔天才回话时
按原单号补登，价格只认当时看到的快照，晚到的调价记录不会改写旧单。
``sample_choices`` 以客单号为主键，回话重试只读回同一条，不会重复计票；
这张单没摆过的款记不上。
"""
from collections import Counter

from domain import briefs, frame_room
from domain.contract import require_text
from runtime.errors import BusinessError

#: 同价异色，可问颜色偏好。
COLOR = "color"
#: 同色异价，可问是否愿意多花一档。
PRICE = "price"

QUESTIONS = (COLOR, PRICE)

#: 客单号可能由不同上游以不同字段名送来，这里都认。
ORDER_FIELDS = (
    "order_ref", "order", "order_id", "order_no", "order_number",
    "guest_order", "customer_order", "ticket", "ref",
)
FITTING_FIELDS = ("fitting", "fitting_ref", "brief", "brief_ref")
CHOICE_FIELDS = ("choice", "chosen", "selected", "frame_ref", "profile", "sku")


def _first(body, names):
    for name in names:
        if body.get(name) is not None:
            return body[name]
    return None


def _question(first, second):
    """两只框能否构成只差一个变量的比较，返回问题类型或 ``None``。"""
    if first["ref"] == second["ref"]:
        return None
    same_finish = first["finish"] == second["finish"]
    same_price = first["price_cents"] == second["price_cents"]
    if same_price and not same_finish:
        return COLOR
    if same_finish and not same_price:
        return PRICE
    return None


def _opening(choice):
    """两边必须呈现同一块画面：开窗范围与转框一致，比较才成立。"""
    return (
        choice.x.keep_start,
        choice.x.keep_end,
        choice.y.keep_start,
        choice.y.keep_end,
        choice.rotation,
    )


def _offers(conn, context):
    """按框款去重后的可售样框，每款取第一条有货的库存批。"""
    offers = {}
    for frame, inventory, choice, _remaining in frame_room.options(conn, context, ""):
        offers.setdefault(frame["ref"], (frame, inventory, choice))
    return offers


def _candidate_pairs(offers):
    """所有「只差一个变量、画面一致」的两框组合，按框号稳定排序。"""
    pairs = []
    ordered = sorted(offers.values(), key=lambda item: item[0]["ref"])
    for index, first in enumerate(ordered):
        for second in ordered[index + 1:]:
            frame_a, _, choice_a = first
            frame_b, _, choice_b = second
            question = _question(frame_a, frame_b)
            if question is None or _opening(choice_a) != _opening(choice_b):
                continue
            pairs.append((first, second, question))
    return pairs


def _dual_capable(offers):
    """能同时找到「同价异色」和「同色异价」对手的框。

    柜台要摆的是「二选一」的对照实验；只有这类框才属于可完整设计的比较集。
    零星多出来、只能单向比较的框（例如样板库里那只孤价原木框）不参与均衡，
    免得把四款正价框的出场次数摊薄。
    """
    items = list(offers.values())
    dual = set()
    for (frame, _, _) in items:
        has_color = any(
            other["price_cents"] == frame["price_cents"] and other["finish"] != frame["finish"]
            for (other, _, _) in items if other["ref"] != frame["ref"]
        )
        has_price = any(
            other["finish"] == frame["finish"] and other["price_cents"] != frame["price_cents"]
            for (other, _, _) in items if other["ref"] != frame["ref"]
        )
        if has_color and has_price:
            dual.add(frame["ref"])
    return dual


def _pairs_for_design(offers):
    """优先用完整的 2×2 比较集；凑不成时退回全部可比组合。"""
    pairs = _candidate_pairs(offers)
    dual = _dual_capable(offers)
    if len(dual) >= 4:
        core = {ref: item for ref, item in offers.items() if ref in dual}
        core_pairs = _candidate_pairs(core)
        if {question for _, _, question in core_pairs} == {COLOR, PRICE}:
            return core_pairs
    return pairs


def _history(conn):
    """从滚动计数读取上台次数与问题分布，避免每次推荐都扫全部历史。"""
    counts = Counter({
        row["frame_ref"]: row["appearances"]
        for row in conn.execute("SELECT frame_ref, appearances FROM sample_tally")
    })
    questions = Counter({
        row["question"]: row["asked"]
        for row in conn.execute("SELECT question, asked FROM sample_question_tally")
    })
    return counts, questions


def _tally(conn, first, second, question):
    """持久累加一次摆台，让后续推荐无需重扫历史。"""
    for reference in (first[0]["ref"], second[0]["ref"]):
        conn.execute(
            "INSERT INTO sample_tally (frame_ref, appearances) VALUES (?, 1)"
            " ON CONFLICT(frame_ref) DO UPDATE SET appearances=appearances+1",
            (reference,),
        )
    conn.execute(
        "INSERT INTO sample_question_tally (question, asked) VALUES (?, 1)"
        " ON CONFLICT(question) DO UPDATE SET asked=asked+1",
        (question,),
    )


def _rank(pair, counts, questions):
    """露面最少的组合优先；其次均衡问题类型；最后用框号保证可复现。"""
    first, second, question = pair
    left, right = first[0]["ref"], second[0]["ref"]
    return (
        max(counts[left], counts[right]),
        counts[left] + counts[right],
        questions[question],
        left,
        right,
    )


def _shown(first, second):
    return [
        {
            "profile": frame["ref"],
            "sku": frame["sku"],
            "finish": frame["finish"],
            "price_cents": frame["price_cents"],
            "quoted_price_cents": frame["price_cents"],
        }
        for frame, _inventory, _choice in (first, second)
    ]


def _entry(order_ref, fitting, question, shown):
    result = {
        "status": "paired",
        "question": question,
        "pair": shown,
        "shown": shown,
        "choice": None,
    }
    if order_ref is not None:
        result["order_ref"] = order_ref
        result["fitting"] = fitting
    return result


def _blank(order_ref, status, fitting=None):
    result = {"status": status, "question": None, "pair": [], "shown": [], "choice": None}
    if order_ref is not None:
        result["order_ref"] = order_ref
    if fitting is not None:
        result["fitting"] = fitting
    return result


def _snapshot(conn, order_ref):
    row = conn.execute("SELECT * FROM sample_pairings WHERE order_ref=?", (order_ref,)).fetchone()
    if row is None:
        return None
    choice = conn.execute("SELECT * FROM sample_choices WHERE order_ref=?", (order_ref,)).fetchone()
    shown = [
        {
            "profile": row["left_ref"],
            "sku": row["left_sku"],
            "finish": row["left_finish"],
            "price_cents": row["left_price_cents"],
            "quoted_price_cents": row["left_price_cents"],
        },
        {
            "profile": row["right_ref"],
            "sku": row["right_sku"],
            "finish": row["right_finish"],
            "price_cents": row["right_price_cents"],
            "quoted_price_cents": row["right_price_cents"],
        },
    ]
    chosen = None
    if choice is not None:
        selected = next((item for item in shown if item["profile"] == choice["frame_ref"]), None)
        chosen = {
            "profile": choice["frame_ref"],
            "sku": selected["sku"] if selected else None,
            "price_cents": choice["price_cents"],
            "quoted_price_cents": choice["price_cents"],
            "recorded_at": choice["recorded_at"],
        }
    return {
        "status": "chosen" if chosen is not None else "paired",
        "order_ref": order_ref,
        "fitting": row["fitting_ref"],
        "question": row["question"],
        "pair": shown,
        "shown": shown,
        "choice": chosen,
    }


def _store(conn, order_ref, fitting, fitting_revision, first, second, question):
    frame_a, inventory_a, _ = first
    frame_b, inventory_b, _ = second
    if frame_a["ref"] > frame_b["ref"]:
        frame_a, frame_b = frame_b, frame_a
    conn.execute(
        "INSERT INTO sample_pairings (order_ref, fitting_ref, fitting_revision,"
        " left_ref, right_ref, left_revision, right_revision, left_sku, right_sku,"
        " left_finish, right_finish, left_price_cents, right_price_cents, question)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            order_ref, fitting, fitting_revision,
            frame_a["ref"], frame_b["ref"], frame_a["revision"], frame_b["revision"],
            frame_a["sku"], frame_b["sku"], frame_a["finish"], frame_b["finish"],
            frame_a["price_cents"], frame_b["price_cents"], question,
        ),
    )
    _tally(conn, (frame_a, inventory_a, None), (frame_b, inventory_b, None), question)
    return _entry(order_ref, fitting, question,
                  _shown((frame_a, inventory_a, None), (frame_b, inventory_b, None)))


def _log_showing(conn, order_ref, question, first, second):
    conn.executemany(
        "INSERT INTO sample_showings (order_ref, frame_ref, question) VALUES (?,?,?)",
        [(order_ref, first[0]["ref"], question), (order_ref, second[0]["ref"], question)],
    )
    _tally(conn, first, second, question)


def _pick(conn, pairs, counts, questions):
    return min(pairs, key=lambda pair: _rank(pair, counts, questions))


def _resolve_fitting(conn, order_ref):
    """把客单号落到一份当前有效的配幅参数上。

    先认客单号就是 brief 号；再按 ``print_runs.order_ref`` 逆推 brief；
    最后若全场只有一份有效配幅，就用它。找不到时返回 ``None``。
    """
    if briefs.read_live(conn, order_ref) is not None:
        return order_ref
    for paper in conn.execute(
        "SELECT ref FROM print_runs_current WHERE order_ref=? AND withdrawn=0 ORDER BY ref", (order_ref,)
    ):
        zone = conn.execute(
            "SELECT ref FROM protect_zones_current WHERE print_runs_ref=? AND withdrawn=0 ORDER BY ref",
            (paper["ref"],),
        ).fetchone()
        if zone is None:
            continue
        brief = conn.execute(
            "SELECT ref FROM briefs_current WHERE protect_zones_ref=? AND withdrawn=0 ORDER BY ref",
            (zone["ref"],),
        ).fetchone()
        if brief is not None and briefs.read_live(conn, brief["ref"]) is not None:
            return brief["ref"]
    live = [
        row["ref"] for row in conn.execute("SELECT ref FROM briefs_current WHERE withdrawn=0 ORDER BY ref")
        if briefs.read_live(conn, row["ref"]) is not None
    ]
    return live[0] if len(live) == 1 else None


def _recommend_one(conn, order_ref, fitting):
    existing = _snapshot(conn, order_ref)
    if existing is not None:
        if existing["fitting"] != fitting:
            raise BusinessError("This order already has a different sample pair", code="order_conflict")
        return existing
    context = frame_room.state(conn, fitting)
    if context is None:
        return _blank(order_ref, "needs_review", fitting)
    pairs = _pairs_for_design(_offers(conn, context))
    if not pairs:
        return _blank(order_ref, "no_pair", fitting)
    counts, questions = _history(conn)
    first, second, question = _pick(conn, pairs, counts, questions)
    return _store(conn, order_ref, fitting, context[0]["revision"], first, second, question)


def _rotate(conn, fitting, count):
    """没有客单号时，按历史均衡连续摆出一批样框（柜台临时试摆）。"""
    context = frame_room.state(conn, fitting)
    if context is None:
        return [_blank(None, "needs_review", fitting) for _ in range(count)]
    pairs = _pairs_for_design(_offers(conn, context))
    if not pairs:
        return [_blank(None, "no_pair", fitting) for _ in range(count)]
    counts, questions = _history(conn)
    showings = []
    for _ in range(count):
        first, second, question = _pick(conn, pairs, counts, questions)
        counts[first[0]["ref"]] += 1
        counts[second[0]["ref"]] += 1
        questions[question] += 1
        showings.append((question, first, second))
    for question, first, second in showings:
        _log_showing(conn, None, question, first, second)
    return [_entry(None, fitting, question,
                   _shown((first[0], first[1], None), (second[0], second[1], None)))
            for question, first, second in showings]


def _batch(conn, requests):
    """同一趟事务里为一组客单配对；同一配幅参数只算一次可售组合。"""
    results = []
    pending = []
    for order_ref, fitting in requests:
        existing = _snapshot(conn, order_ref)
        if existing is not None:
            if existing["fitting"] != fitting:
                raise BusinessError("This order already has a different sample pair", code="order_conflict")
            results.append(existing)
        else:
            pending.append((order_ref, fitting))
    if not pending:
        return results

    fittings = {fitting for _, fitting in pending}
    if len(fittings) != 1:
        for order_ref, fitting in pending:
            results.append(_recommend_one(conn, order_ref, fitting))
        return results

    fitting = pending[0][1]
    context = frame_room.state(conn, fitting)
    if context is None:
        results.extend(_blank(order_ref, "needs_review", fitting) for order_ref, _ in pending)
        return results
    pairs = _pairs_for_design(_offers(conn, context))
    if not pairs:
        results.extend(_blank(order_ref, "no_pair", fitting) for order_ref, _ in pending)
        return results

    counts, questions = _history(conn)
    for order_ref, _fitting in pending:
        first, second, question = _pick(conn, pairs, counts, questions)
        results.append(_store(conn, order_ref, fitting, context[0]["revision"], first, second, question))
        counts[first[0]["ref"]] += 1
        counts[second[0]["ref"]] += 1
        questions[question] += 1
    return results


def _requests(conn, body):
    batch = body.get("orders")
    if batch is None:
        batch = body.get("order_refs")
    if batch is None:
        batch = body.get("tickets")
    if batch is not None:
        if not isinstance(batch, list) or not batch:
            raise BusinessError("orders expects a non-empty list", 400, code="invalid_field")
        default_fitting = _first(body, FITTING_FIELDS)
        requests = []
        for item in batch:
            if isinstance(item, str):
                record = {"order_ref": item}
            elif isinstance(item, dict):
                record = item
            else:
                raise BusinessError("Each order must be an object or order reference", 400, code="invalid_field")
            order_ref = require_text({"order_ref": _first(record, ORDER_FIELDS)}, "order_ref", limit=80)
            fitting = _first(record, FITTING_FIELDS) or default_fitting
            if fitting is None:
                fitting = _resolve_fitting(conn, order_ref)
            if fitting is None:
                raise BusinessError("fitting expects the fitting brief for this order", 400, code="invalid_field")
            requests.append((order_ref, require_text({"fitting": fitting}, "fitting", limit=80)))
        return requests
    order_ref = _first(body, ORDER_FIELDS)
    if order_ref is None:
        return None
    order_ref = require_text({"order_ref": order_ref}, "order_ref", limit=80)
    fitting = _first(body, FITTING_FIELDS)
    if fitting is None:
        fitting = _resolve_fitting(conn, order_ref)
    if fitting is None:
        raise BusinessError("fitting expects the fitting brief for this order", 400, code="invalid_field")
    return [(order_ref, require_text({"fitting": fitting}, "fitting", limit=80))]


def _resolve_choice(body):
    value = _first(body, CHOICE_FIELDS)
    if value is None:
        return None
    return require_text({"choice": value}, "choice", limit=400)


def recommend(conn, body, role):
    """给一张或一批客单摆一对能当场比较的样框，并把当时报价冻结在原单上。"""
    choice = _resolve_choice(body)
    if choice is not None:
        order_ref = _first(body, ORDER_FIELDS)
        if order_ref is None:
            raise BusinessError("Recording a choice needs the order reference", 400, code="invalid_field")
        return choose(conn, {**body, "order_ref": order_ref, "choice": choice}, role)
    requests = _requests(conn, body)
    if requests is not None:
        results = _batch(conn, requests)
        if len(results) == 1 and len(requests) == 1 and body.get("orders") is None \
                and body.get("order_refs") is None and body.get("tickets") is None:
            return results[0]
        return {"status": "paired", "count": len(results), "entries": results, "pairs": results}
    fitting = _first(body, FITTING_FIELDS)
    if fitting is not None:
        fitting = require_text({"fitting": fitting}, "fitting", limit=80)
        if briefs.read_live(conn, fitting) is None:
            # 裸 fitting 其实是客单号：按客单摆一对。
            resolved = _resolve_fitting(conn, fitting)
            if resolved is None:
                return _blank(fitting, "needs_review")
            return _recommend_one(conn, fitting, resolved)
        count = body.get("count", 1)
        if type(count) is not int or not 1 <= count <= 100:
            raise BusinessError("count expects an integer from 1 to 100", 400, code="invalid_field")
        results = _rotate(conn, fitting, count)
        if count == 1 and body.get("count") is None:
            return results[0]
        return {"status": "paired", "count": len(results), "entries": results, "pairs": results}
    raise BusinessError("order_ref expects the guest order reference", 400, code="invalid_field")


def needs_ticket_level_fit(conn, body):
    """这个 ``recommend-frame-fit`` 请求是否在点某张客单的样框。

    旧的 ``finish`` 查询继续走全量配幅列表；只要出现客单号、批量、轮换次数，
    或者裸 ``fitting`` 自己不是一份有效 brief，就按客单样框处理。
    """
    if (body.get("orders") is not None or body.get("order_refs") is not None
            or body.get("tickets") is not None or body.get("count") is not None
            or _first(body, ORDER_FIELDS) is not None):
        return True
    if body.get("finish") is None:
        value = _first(body, FITTING_FIELDS)
        if isinstance(value, str) and value.strip() and briefs.read_live(conn, value.strip()) is None:
            return True
    return False


def frame_fit(conn, body, role):
    """``recommend-frame-fit`` 入口：带客单号时摆一对样框，否则沿用旧的全量配幅列表。"""
    if needs_ticket_level_fit(conn, body):
        return recommend(conn, body, role)
    return frame_room.list_fits(conn, body, role)


def inspect(conn, body, role):
    """按原单号读回当时摆的两款、当时报价和客人最后的选择。"""
    order_ref = require_text({"order_ref": _first(body, ORDER_FIELDS)}, "order_ref", limit=80)
    return _snapshot(conn, order_ref) or _blank(order_ref, "none")


def list_pairs(conn, body, role):
    maximum = body.get("limit", 25)
    if type(maximum) is not int or not 1 <= maximum <= 100:
        raise BusinessError("limit expects an integer from 1 to 100", 400, code="invalid_field")
    rows = conn.execute(
        "SELECT order_ref FROM sample_pairings ORDER BY shown_at DESC, order_ref LIMIT ?", (maximum,)
    ).fetchall()
    return {"entries": [_snapshot(conn, row["order_ref"]) for row in rows]}


def _sides(pairing):
    return (
        (pairing["left_ref"], pairing["left_sku"], pairing["left_price_cents"]),
        (pairing["right_ref"], pairing["right_sku"], pairing["right_price_cents"]),
    )


def choose(conn, body, role):
    """补登客人挑中的那款；只认当时摆上台的款和当时报价。"""
    order_ref = require_text({"order_ref": _first(body, ORDER_FIELDS)}, "order_ref", limit=80)
    pairing = conn.execute("SELECT * FROM sample_pairings WHERE order_ref=?", (order_ref,)).fetchone()
    if pairing is None:
        raise BusinessError("This order has no sample pair on the counter", 404, code="no_pairing")

    chosen = _resolve_choice(body)
    if chosen is None:
        raise BusinessError("choice expects the displayed frame reference or SKU", 400, code="invalid_field")
    sides = _sides(pairing)
    selected = next((side for side in sides if chosen in (side[0], side[1])), None)
    if selected is None:
        raise BusinessError("The chosen frame was not shown on this order", code="not_shown")

    previous = conn.execute("SELECT * FROM sample_choices WHERE order_ref=?", (order_ref,)).fetchone()
    if previous is not None:
        if previous["frame_ref"] != selected[0]:
            raise BusinessError("This order already recorded a different choice", code="choice_conflict")
        return _snapshot(conn, order_ref)

    # 报价沿用摆台时冻结的价格，而不是此刻 frames 表里的价格。
    conn.execute(
        "INSERT INTO sample_choices (order_ref, frame_ref, price_cents) VALUES (?,?,?)",
        (order_ref, selected[0], selected[2]),
    )
    return _snapshot(conn, order_ref)
