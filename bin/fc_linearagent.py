"""Linear for a workspace that is signed in in the browser: compose's own GraphQL questions, answered with the tools of Linear's server for
agents, in the shape they ask for. It is the one way in to the resolvers, which are in the modules imported here, so none is ever asked before
all of them are known. Nothing on a pasted key's way imports it (fc_linearapi.linear_gql does, once it holds a sign-in)."""
import fc_lineardocs, fc_lineardoor, fc_linearedits, fc_lineargql, fc_linearissues, fc_linearteams  # noqa: F401  each adds its resolvers to ROOTS

ROOTS, Door, Unknown, Refused, Changed = fc_lineardoor.ROOTS, fc_lineardoor.Door, fc_lineardoor.Unknown, fc_lineardoor.Refused, fc_lineardoor.Changed
signed_address = fc_linearteams.signed_address


def answer(path, holder, query, variables, deadline):
    """What Linear's ordinary API would answer under `data`, for the workspace that holds the sign-in."""
    question, door = fc_lineargql.parse(query, variables), Door(path, holder, deadline)
    root = question.field
    if (question.operation, root.name) not in ROOTS:
        raise Unknown(root.name)
    out = fc_lineargql.shaped((root,), None, lambda of, name, arguments: ROOTS[question.operation, name](door, root) if of is None else fc_lineardoor.field_of(of, name, arguments))
    fc_linearedits.labels_given(out)
    return out
