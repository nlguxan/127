from flask import g, request

from .domain import details


def filtered(db, confirmed=False, *, summary=False, pending=False):
    clauses = []
    args = []
    if g.user["role"] == "reviewer":
        clauses.append("state!='草稿'")
    elif g.user["role"] == "operator":
        if request.endpoint == "index" and request.args.get("scope") != "lab":
            clauses.append("(owner=? OR (owner='' AND state='草稿'))")
        else:
            clauses.append("(state!='草稿' OR owner IN ('',?))")
        args.append(g.user["code"])
    for name, column in [("device", "device"), ("owner", "owner"), ("state", "state")]:
        value = request.args.get(name)
        if value:
            clauses.append(column + "=?")
            args.append(value)
    for name, op in [("from", ">="), ("to", "<=")]:
        value = request.args.get(name)
        if value:
            clauses.append(
                "substr(json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.start'),1,10)"
                + op
                + "?"
            )
            args.append(value)
    if pending:
        clauses.append("state='待复核'")
    if confirmed:
        clauses.extend(
            [
                "state='已确认'",
                "NOT EXISTS (SELECT 1 FROM records newer WHERE newer.parent=records.id AND newer.state='已确认')",
            ]
        )
    result = request.args.get("result")
    columns = "id,device,name,owner,state,meta" if summary and not result else "*"
    results = db.execute(
        "SELECT "
        + columns
        + " FROM records"
        + (" WHERE " + " AND ".join(clauses) if clauses else "")
        + " ORDER BY rowid DESC",
        args,
    ).fetchall()
    return [r for r in results if not result or details(r)["overall"] == result]
