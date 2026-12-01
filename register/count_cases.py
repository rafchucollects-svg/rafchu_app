"""Investigate physical-count discrepancies while preserving the original count and custody ledger."""
import base64
import binascii
import json
import re

import fulfillment
import ledger


_CATEGORIES = {"missing":"missing_ids","unexpected":"unexpected_ids","movement":"changed_ids","quantity":"quantity_skus"}
_CASE_KEY = """kind='review_stocktake_case' AND json_extract(data,'$.stocktake_id')=?
    AND json_extract(data,'$.category')=? AND json_extract(data,'$.copy_id')=?"""
_STOCK_KINDS = ("receive","move","sell","return_sale","transfer.dispatched","transfer.received","transfer.returned",
                "service.sent","service.returned")


def _custody_events(conn, case, event_id=None):
    # A handover can cover several paid copies, so its audited sale links carry the
    # copy identity instead of events.card_id. An unrelated dispatch cannot close a case.
    kinds = ','.join('?' for _ in _STOCK_KINDS)
    channels = ','.join('?' for _ in fulfillment.LOCAL_CHANNELS)
    copy_id = case['copy_id']
    activation = fulfillment._activation(conn)
    cutoff = activation['id'] if activation else 2**63-1
    before = case.get('before_review',2**63-1)
    # An original receipt cannot establish why stock known to be present at
    # opening is now missing. Unexpected copies may need their older identity evidence.
    after = case['start_event'] if case['category'] in ('missing','movement') else 0
    if not fulfillment._has(conn,'fulfillment_sales'):
        # A checkpoint from before fulfillment has per-copy stock events only.
        sql=f"SELECT id,kind,created_at,actor_name FROM events WHERE card_id=? AND kind IN ({kinds}) AND id>?"
        args=[copy_id,*_STOCK_KINDS,after]
        if event_id is not None:
            sql+=" AND id=?"
            args.append(event_id)
        return conn.execute(sql+" ORDER BY id DESC LIMIT 30",args)
    sql = f"""SELECT * FROM (
        SELECT id,kind,created_at,actor_name FROM events WHERE card_id=? AND kind IN ({kinds})
        AND (kind<>'sell' OR id<? OR lower(trim(json_extract(data,'$.channel'))) IN ({channels}))
        UNION ALL SELECT e.id,e.kind,e.created_at,e.actor_name FROM fulfillment_sales s
        JOIN fulfillment_stages f ON f.sale_id=s.sale_id AND f.step='dispatch'
        JOIN events e ON e.id=f.event_id AND e.kind='fulfillment.dispatch' WHERE s.card_id=? AND s.sale_id<?
        UNION SELECT e.id,e.kind,e.created_at,e.actor_name FROM fulfillment_sales s JOIN events e
           ON json_extract(e.data,'$.channel')=lower(trim(s.channel))
           AND json_extract(e.data,'$.order_id')=substr(s.reference,1,instr(s.reference,'/')-1)
           AND e.kind='fulfillment.source' AND json_extract(e.data,'$.status')='external'
           WHERE s.card_id=? AND s.sale_id<? AND EXISTS(SELECT 1 FROM json_each(e.data,'$.managed') m
              WHERE json_extract(m.value,'$[0]')=s.reference AND json_extract(m.value,'$[1]')=s.card_id)
    ) WHERE id>?"""
    args = [copy_id,*_STOCK_KINDS,cutoff,*fulfillment.LOCAL_CHANNELS,copy_id,before,copy_id,before,after]
    if event_id is not None:
        sql += ' AND id=?'
        args.append(event_id)
    return conn.execute(sql+' ORDER BY id DESC LIMIT 30',args)
_PAGE_SIZE = 30
_HISTORY_SIZE = 40
_LATE_HISTORY_SIZE = 12


def init_db(conn):
    conn.execute("""CREATE INDEX IF NOT EXISTS stocktake_case_history ON events(
        json_extract(data,'$.stocktake_id'),json_extract(data,'$.category'),json_extract(data,'$.copy_id'),id)
        WHERE kind='review_stocktake_case'""")
    conn.execute("""CREATE INDEX IF NOT EXISTS stocktake_closed_event
        ON events(json_extract(data,'$.stocktake.id'),id) WHERE kind='stocktake'""")
    conn.execute("""CREATE INDEX IF NOT EXISTS stocktake_investigation_team_history ON events(id)
        WHERE kind IN ('team.create','team.disable')""")


def _late_observations(conn, count_id, copy_id):
    # A device's clock measures when it queued a scan. Ledger order establishes
    # that the register received it after this exact count had already closed.
    rows=conn.execute("""SELECT e.id,e.actor_name,e.created_at,json_extract(e.data,'$.queued_at') AS queued_at,
        count(*) AS occurrences FROM events e JOIN json_each(e.data,'$.card_ids') scan ON scan.value=?
        WHERE e.kind='stocktake.late_scan' AND json_extract(e.data,'$.stocktake_id')=?
        AND e.id>(SELECT id FROM events WHERE kind='stocktake' AND json_extract(data,'$.stocktake.id')=?
                  ORDER BY id LIMIT 1) GROUP BY e.id ORDER BY e.id DESC LIMIT ?""",
        (copy_id,count_id,count_id,_LATE_HISTORY_SIZE+1)).fetchall()
    return [dict(row) for row in rows[:_LATE_HISTORY_SIZE]],len(rows)>_LATE_HISTORY_SIZE


def _identity(p):
    count = ledger._text(p,"stocktake_id",required=True).upper()
    category = ledger._text(p,"category",required=True)
    copy = ledger._text(p,"copy_id",required=True,limit=80).upper()
    if not re.fullmatch(r"CT-[0-9A-F]{16}",count) or category not in _CATEGORIES:
        raise ledger.LedgerError("Choose a valid completed count and discrepancy category.")
    return count,category,copy


def _base(conn, keys):
    count,category,copy = keys
    table = _CATEGORIES[category]
    original = conn.execute(f"""SELECT id AS stocktake_id,location,reference,completed_at,start_event
        FROM stocktakes WHERE id=? AND status='completed' AND EXISTS (
            SELECT 1 FROM json_each(stocktakes.{table}) WHERE value=?)""", (count,copy)).fetchone()
    if not original:
        raise ledger.LedgerError("This discrepancy is absent from the completed count.",404)
    prior = conn.execute("SELECT id,data FROM events WHERE " + _CASE_KEY + " ORDER BY id DESC LIMIT 1", keys).fetchone()
    info = dict(original,**_initial_case(keys))
    if prior:
        saved = json.loads(prior["data"])
        info.update({k:saved[k] for k in ("status","assignee_id","assignee_name","outcome","linked_event_id","linked_request_id")})
        info["revision"] = prior["id"]
    return info


def _initial_case(keys):
    count,category,copy=keys
    return dict(stocktake_id=count,category=category,copy_id=copy,revision=0,status="unassigned",assignee_id="",
                assignee_name="",outcome="",linked_event_id=None,linked_request_id="")


def _active(conn, operator):
    member = conn.execute("SELECT id,name FROM operators WHERE id=? AND active=1", (operator,)).fetchone()
    return dict(member) if member else None


def _access(actor, info):
    if actor["role"] not in ("owner","manager") and info["assignee_id"] != actor["id"]:
        raise ledger.LedgerError("This investigation is assigned to another operator.",403)


def _known_event(conn, info, event_id):
    if type(event_id) is not int or not 1 <= event_id < 2**63:
        raise ledger.LedgerError("Enter the custody event number for this copy.")
    row = _custody_events(conn,info,event_id).fetchone()
    if not row:
        when = " after the count opened" if info['category'] in ('missing','movement') else ""
        raise ledger.LedgerError("Choose physical custody evidence recorded for this copy"+when+
                                 ". For a tracked online sale, use its completed handover.",409)
    return row["id"]


def _approved_loss(conn, info, request_id):
    if not isinstance(request_id,str) or not re.fullmatch(r"WR-[0-9A-F]{16}", request_id):
        raise ledger.LedgerError("Choose the independently approved write-off for this copy.")
    row = conn.execute("""SELECT e.id FROM writeoff_requests AS w
        JOIN events AS e ON e.card_id=w.card_id AND e.kind='writeoff' AND e.actor_id=w.resolved_by
             AND json_extract(e.data,'$.request.id')=w.id
        WHERE w.id=? AND w.card_id=? AND w.status='approved' AND w.requested_by<>w.resolved_by
            AND e.id>? ORDER BY e.id DESC LIMIT 1""",(request_id,info["copy_id"],info["start_event"])).fetchone()
    if not row:
        raise ledger.LedgerError("Loss closure requires this copy’s completed, independently approved write-off after the count opened.",409)
    return row["id"]


def _review_data(conn, actor, payload, info, active_operator):
    _access(actor,info)
    revision = payload.get("revision")
    if type(revision) is not int or revision != info["revision"]:
        raise ledger.LedgerError("The investigation changed. Reopen it to review the latest entry.",409)
    action = ledger._text(payload,"action",required=True)
    if action not in ("assign","note","escalate","found","stock_event","approved_loss","reopen"):
        raise ledger.LedgerError("Choose a supported investigation action.")
    if actor["role"] == "staff" and action not in ("note","escalate"):
        raise ledger.LedgerError("A manager must assign, close or reopen an investigation.",403)
    note = ledger._text(payload,"note",required=action != "assign",limit=1000)
    if info["status"] == "closed" and action != "reopen":
        raise ledger.LedgerError("Reopen the closed investigation before changing it.",409)
    if action == "reopen" and info["status"] != "closed":
        raise ledger.LedgerError("This investigation is already open.",409)
    active = active_operator(info["assignee_id"])
    if not active and action not in ("assign","note","reopen"):
        raise ledger.LedgerError("Assign this investigation to an active operator first.",409)

    state = {k:info[k] for k in ("stocktake_id","category","copy_id","status","assignee_id","assignee_name",
                                 "outcome","linked_event_id","linked_request_id")}
    if info['category']=='quantity' and action in ('stock_event','approved_loss'):
        raise ledger.LedgerError('Recount this SKU and record the finding before closing its quantity discrepancy.',409)
    if action == "assign":
        member = active_operator(ledger._text(payload,"assignee_id",required=True))
        if not member:
            raise ledger.LedgerError("Select an active store operator.",409)
        if member["id"] == info["assignee_id"]:
            raise ledger.LedgerError("That operator already owns this investigation.",409)
        state.update(assignee_id=member["id"],assignee_name=member["name"])
        if state["status"] != "escalated":
            state["status"] = "assigned"
    elif action == "escalate":
        state["status"] = "escalated"
    elif action == "reopen":
        state.update(status="assigned" if active else "unassigned",outcome="",linked_event_id=None,linked_request_id="")
    elif action in ("found","stock_event","approved_loss"):
        state.update(status="closed",outcome=action)
        if action == "stock_event":
            state["linked_event_id"] = _known_event(conn,info,payload.get("linked_event_id"))
        if action == "approved_loss":
            if info["category"] == "unexpected":
                raise ledger.LedgerError("An unexpected physical item must be identified or recounted.")
            request = ledger._text(payload,"linked_request_id",required=True).upper()
            state.update(linked_request_id=request,linked_event_id=_approved_loss(conn,info,request))
    return state,dict(state,action=action,note=note,prior_event=revision)


def review(conn, actor, payload, at):
    if not conn.in_transaction:
        raise RuntimeError("Review stocktake cases through the ledger")
    info = _base(conn,_identity(payload))
    state,data = _review_data(conn,actor,payload,info,lambda operator:_active(conn,operator))
    event = ledger._record(conn,actor,"review_stocktake_case",data,at)
    return {"event_id":event,"case":dict(state,revision=event)}


def _operator_history(conn):
    # Demo and older registers can have named accounts predating team.create.
    members={r['id']:dict(r,created=0,disabled=None if r['active'] else 0)
             for r in conn.execute("SELECT id,name,role,active FROM operators")}
    for row in conn.execute("SELECT id,kind,data FROM events WHERE kind IN ('team.create','team.disable') ORDER BY id"):
        data=json.loads(row['data'])
        if row['kind']=='team.create':
            member=members.get(data['id'])
            if member:
                member.update(name=data['name'],role=data['role'],created=row['id'])
        else:
            member=members.get(data['operator_id'])
            if member:
                member['disabled']=row['id']
    return members


def _member_at(members,operator,event):
    member=members.get(operator)
    if member and member['created']<event and (member['disabled'] is None or event<member['disabled']):
        return member
    return None


def _reviewed_count(conn,count,category):
    path='$.stocktake.'+_CATEGORIES[category]
    closed=conn.execute("""SELECT id,json_extract(data,'$.stocktake.start_event') AS opening FROM events
        WHERE kind='stocktake' AND json_extract(data,'$.stocktake.id')=?
          AND json_extract(data,'$.stocktake.status')='completed' AND json_type(data,?)='array'
        ORDER BY id LIMIT 1""",(count,path)).fetchone()
    if not closed:
        raise ValueError
    # A 100,000-copy closing report may contain only a few investigated copies.
    # Stream the recorded category once and retain only those with review history.
    copies={r[0] for r in conn.execute("""SELECT j.value FROM events e,json_each(e.data,?) j
        WHERE e.id=? AND j.type='text' AND j.value IN (SELECT json_extract(data,'$.copy_id') FROM events
            WHERE kind='review_stocktake_case' AND json_extract(data,'$.stocktake_id')=?
              AND json_extract(data,'$.category')=?)""",(path,closed['id'],count,category))}
    return closed,copies


def verify(conn):
    """Replay cases against the original count and operator and stock evidence available at the time."""
    rows=conn.execute("""SELECT id,card_id,actor_id,actor_name,actor_role,data FROM events WHERE kind='review_stocktake_case'
        ORDER BY json_extract(data,'$.stocktake_id'),json_extract(data,'$.category'),json_extract(data,'$.copy_id'),id""")
    members=previous=category_key=None
    event=0
    try:
        for row in rows:
            event=row['id']
            data=json.loads(row['data'])
            keys=_identity(data)
            if members is None:
                if not fulfillment._has(conn,'operators'):
                    raise ValueError
                members=_operator_history(conn)
            actor=_member_at(members,row['actor_id'],event)
            if (not actor or row['card_id'] is not None or actor['name']!=row['actor_name']
                    or actor['role']!=row['actor_role'] or actor['role'] not in ('owner','manager','staff')):
                raise ValueError
            if category_key!=keys[:2]:
                category_key=keys[:2]
                closed,copies=_reviewed_count(conn,*category_key)
            if keys!=previous:
                if event<=closed['id'] or keys[2] not in copies:
                    raise ValueError
                previous=keys
                info=dict(_initial_case(keys),start_event=closed['opening'])
            info['before_review']=event
            state,expected=_review_data(conn,actor,dict(data,revision=data['prior_event']),info,
                                       lambda member:_member_at(members,member,event))
            if (ledger._json(expected)!=ledger._json(data)
                    or (state['linked_event_id'] is not None and state['linked_event_id']>=event)):
                raise ValueError
            info.update(state,revision=event)
    except (ledger.LedgerError,KeyError,TypeError,ValueError,AttributeError):
        return f"Stocktake investigation at event {event} differs from its count, assignment or custody evidence."
    return None


def _query(params,key):
    value = params.get(key,[""])
    if not isinstance(value,list) or len(value)!=1 or not isinstance(value[0],str):
        raise ledger.LedgerError("Invalid investigation query.")
    return value[0].strip()


def _cursor(raw):
    if not raw:
        return None
    if len(raw)>1000:
        raise ledger.LedgerError("Invalid investigation cursor.")
    try:
        at,count,category,copy = json.loads(base64.b64decode(raw.encode("ascii"),altchars=b"-_",validate=True))
        if not all(isinstance(value,str) and 0<len(value)<=100 for value in (at,count,category,copy)):
            raise ValueError
        _identity(dict(stocktake_id=count,category=category,copy_id=copy))
    except (ValueError,TypeError,UnicodeError,binascii.Error):
        raise ledger.LedgerError("Invalid investigation cursor.") from None
    return at,count,category,copy


def list_cases(conn, actor, params):
    filt = _query(params,"filter") or "open"
    category = _query(params,"category")
    count_id = _query(params,"stocktake_id")
    query = ledger._text({"q":_query(params,"q")},"q",limit=120)
    cursor = _cursor(_query(params,"before"))
    if filt not in ("open","mine","unassigned","escalated","closed","all") or (category and category not in _CATEGORIES):
        raise ledger.LedgerError("Choose a valid investigation filter.")
    if count_id and not re.fullmatch(r"CT-[0-9A-F]{16}",count_id):
        raise ledger.LedgerError("Invalid completed count ID.")
    sql_args = []
    count_where = "status='completed'"
    if count_id:
        count_where += " AND id=?"
        sql_args.append(count_id)
    selects = []
    for name,array in _CATEGORIES.items():
        if category and category != name:
            continue
        selects.append(f"""SELECT c.id AS stocktake_id,c.location,c.reference,c.completed_at,'{name}' AS category,
            tag.value AS copy_id FROM counts AS c JOIN json_each(c.{array}) AS tag""")
    cte = "WITH counts AS (SELECT * FROM stocktakes WHERE "+count_where+"), issues AS (" + " UNION ALL ".join(selects) + """),
    current AS (
        SELECT i.*,COALESCE(e.id,0) AS revision,
            COALESCE(json_extract(e.data,'$.status'),'unassigned') AS status,
            COALESCE(json_extract(e.data,'$.assignee_id'),'') AS assignee_id,
            COALESCE(json_extract(e.data,'$.assignee_name'),'') AS assignee_name,
            COALESCE(a.active,0) AS assignee_active,COALESCE(card.name,'') AS card_name
        FROM issues AS i
        LEFT JOIN events AS e ON e.id=(SELECT id FROM events WHERE kind='review_stocktake_case'
            AND json_extract(data,'$.stocktake_id')=i.stocktake_id AND json_extract(data,'$.category')=i.category
            AND json_extract(data,'$.copy_id')=i.copy_id ORDER BY id DESC LIMIT 1)
        LEFT JOIN operators AS a ON a.id=json_extract(e.data,'$.assignee_id')
        LEFT JOIN cards AS card ON card.id=i.copy_id
    ) """
    where = []
    if actor["role"] not in ("manager","owner") or filt == "mine":
        where.append("assignee_id=?")
        sql_args.append(actor["id"])
    if filt == "closed":
        where.append("status='closed'")
    elif filt != "all":
        where.append("status<>'closed'")
    if filt == "escalated": where.append("status='escalated'")
    if filt == "unassigned": where.append("assignee_active=0")
    if query:
        where.append("instr(lower(copy_id||' '||card_name||' '||stocktake_id||' '||location||' '||reference||' '||assignee_name),lower(?))")
        sql_args.append(query)
    where_sql = " AND ".join(where) or "1"
    owns = not conn.in_transaction
    if owns: conn.execute("BEGIN")
    try:
        total = conn.execute(cte+"SELECT COUNT(*) FROM current WHERE "+where_sql,sql_args).fetchone()[0]
        if cursor:
            where_sql += " AND (completed_at,stocktake_id,category,copy_id)<(?,?,?,?)"
            sql_args.extend(cursor)
        order = " ORDER BY completed_at DESC,stocktake_id DESC,category DESC,copy_id DESC LIMIT ?"
        data = [dict(row) for row in conn.execute(cte+"SELECT * FROM current WHERE "+where_sql+order,
                                                  [*sql_args,_PAGE_SIZE+1])]
        items = data[:_PAGE_SIZE]
        next_cursor = None
        if len(data)>_PAGE_SIZE:
            row = items[-1]
            position = [row[key] for key in ("completed_at","stocktake_id","category","copy_id")]
            next_cursor = base64.urlsafe_b64encode(json.dumps(position).encode()).decode()
        return {"items":items,"total":total,"before":next_cursor}
    finally:
        if owns: conn.rollback()


def details(conn, actor, params):
    keys = _identity({k:_query(params,k) for k in ("stocktake_id","category","copy_id")})
    before = _query(params,"before")
    if before and not re.fullmatch(r"[1-9][0-9]{0,17}",before):
        raise ledger.LedgerError("Invalid investigation history cursor.")
    owns = not conn.in_transaction
    if owns: conn.execute("BEGIN")
    try:
        info = _base(conn,keys)
        _access(actor,info)
        info["assignee_active"] = bool(_active(conn,info["assignee_id"]))
        copy = conn.execute("SELECT id,name,status,location FROM cards WHERE id=?", (info["copy_id"],)).fetchone()
        if info['category']=='quantity':
            observation = conn.execute("""SELECT q.value FROM events e JOIN json_each(e.data,'$.quantity_counts') q
                         WHERE e.kind='stocktake' AND json_extract(e.data,'$.stocktake.id')=?
                         AND json_extract(q.value,'$.sku')=?""",(info['stocktake_id'],info['copy_id'])).fetchone()
            info['quantity_count']=json.loads(observation[0])
        history = conn.execute("SELECT id,created_at,actor_name,actor_role,data FROM events WHERE " + _CASE_KEY +
            (" AND id<?" if before else "") + " ORDER BY id DESC LIMIT ?",
            [*keys,*([int(before)] if before else []),_HISTORY_SIZE+1]).fetchall()
        entries = []
        for row in history[:_HISTORY_SIZE]:
            entry = dict(row)
            entry["data"] = json.loads(entry["data"])
            entries.append(entry)
        manager = actor["role"] in ("owner","manager")
        operators = conn.execute("SELECT id,name FROM operators WHERE active=1 ORDER BY name COLLATE NOCASE") if manager else ()
        events = _custody_events(conn,info)
        requests = conn.execute("""SELECT id,status,created_at,resolved_at,requested_name,resolved_name
            FROM writeoff_requests WHERE card_id=? ORDER BY created_at DESC LIMIT 30""", (info["copy_id"],))
        late,more_late=_late_observations(conn,info["stocktake_id"],info["copy_id"])
        return {"case":info,"copy":dict(copy) if copy else None,"operators":[dict(r) for r in operators],
                "stock_events":[dict(r) for r in events],"writeoffs":[dict(r) for r in requests],
                "history":entries,"late_observations":late,"more_late_observations":more_late,
                "before":entries[-1]["id"] if len(history)>_HISTORY_SIZE else None}
    finally:
        if owns: conn.rollback()
