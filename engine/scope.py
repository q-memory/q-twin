"""The tenant scope: every query on workflow data goes through `scoped`, so an id of another tenant is not found.

    rows = connection.execute(scoped(select(project), tenant))
    one = get_one(connection, select(project).where(project.c.id == project_id), tenant)   # or a 404

A table without a tenant column (pack_version) is read joined to the table that has one (project). On the optional
side of an outer join, a row with no match (all NULL) is kept. A subquery in a WHERE clause is a query of its own
and is scoped on its own.
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.sql.dml import Delete, Update

from engine.errors import EngineError
from engine.tenancy import valid_tenant


def _named_froms(clause: sa.FromClause, optional: bool = False) -> list[tuple[sa.FromClause, bool]]:
    """The tables and aliases a FROM clause reads, by the names the query uses for them, each with whether it is
    the optional side of an outer join."""
    if isinstance(clause, sa.Join):
        return (_named_froms(clause.left, optional or clause.full)
                + _named_froms(clause.right, optional or clause.isouter))
    return [(clause, optional)]


def scoped[Statement: (sa.Select, Update, Delete)](statement: Statement, tenant: str, *,
                                                  deleted: bool = False) -> Statement:
    """The statement limited to the tenant's rows: `tenant = :tenant` on every table it reads that has a tenant.

    Rows marked deleted (a project's `deleted`) are left out unless `deleted` is true. A statement that reads
    no table with a tenant column is refused, because it would reach every tenant's rows.
    """
    tenant = valid_tenant(tenant)
    if isinstance(statement, sa.Select):
        froms = [named for clause in statement.get_final_froms() for named in _named_froms(clause)]
    else:
        froms = [(statement.table, False)]
    held = [(clause, optional) for clause, optional in froms if "tenant" in clause.c]
    if not any(not optional for _, optional in held):
        names = ", ".join(sorted(str(getattr(clause, "name", clause)) for clause, _ in froms)) or "nothing"
        raise ValueError(f"the query reads {names}, and none it must match has a tenant column: "
                         "join it to a table with one")
    for clause, optional in held:
        own = clause.c.tenant == tenant
        statement = statement.where(sa.or_(own, clause.c.tenant.is_(None)) if optional else own)
        if not deleted and "deleted" in clause.c:
            statement = statement.where(clause.c.deleted.is_(None))
    return statement


def get_one(connection: sa.Connection, statement: sa.Select, tenant: str) -> sa.Row:
    """The one row the statement finds under the tenant, or a 404 (also when it is another tenant's)."""
    row = connection.execute(scoped(statement, tenant)).first()
    if row is None:
        raise EngineError(404, "not_found", "Not found")
    return row
