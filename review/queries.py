from flask import request

from .domain import details


def filtered(db, confirmed=False):
    clauses = []
    args = []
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
    if confirmed:
        clauses.extend(
            [
                "state='已确认'",
                "NOT EXISTS (SELECT 1 FROM records newer WHERE newer.parent=records.id AND newer.state='已确认')",
            ]
        )
    results = db.execute(
        "SELECT * FROM records"
        + (" WHERE " + " AND ".join(clauses) if clauses else "")
        + " ORDER BY rowid DESC",
        args,
    ).fetchall()
    result = request.args.get("result")
    return [r for r in results if not result or details(r)["overall"] == result]
