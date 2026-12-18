"""MIG size optimization of SIMDRAM Step 1, part 2 (MAJ node reduction).

Sources. SIMDRAM (Hajinazar and Oliveira et al., ASPLOS 2021, Section 4.1 and
Appendix A) reduces the MAJ nodes of the naively converted graph with the
rules and the algorithm "formalized by prior work [7]": Amaru, Gaillardon and
De Micheli, "Majority-Inverter Graph: A Novel Data-Structure and Algorithms
for Efficient Logic Optimization", DAC 2014 (journal version: IEEE TCAD 35(5),
2016). Rules (DAC Section III-B, SIMDRAM Table 4):

    C   M(x,y,z) = M(y,x,z) = M(z,y,x)
    M   M(x,x,z) = x ;  M(x,!x,z) = z
    A   M(x,u,M(y,u,z)) = M(z,u,M(y,u,x))
    D   M(x,y,M(u,v,z)) = M(M(x,y,u),M(x,y,v),z)
    I   !M(x,y,z) = M(!x,!y,!z)
    R   M(x,y,z) = M(x,y,z[x/!y])                      (relevance)
    CA  M(x,u,M(y,!u,z)) = M(x,u,M(y,x,z))             (complementary associativity)
    S   F = M(v, M(!v, F[v/u], u), M(!v, F[v/!u], !u))  (substitution)

SIMDRAM's Appendix A describes its reshaping as "M right-to-left, D
left-to-right and R to inflate, A and CA to exchange variables", shown on a
full adder (Fig. 15); that sequence is the proof of rule S in Amaru et al.

Algorithm (Amaru et al., Algorithm 1, "MIG algebraic size optimization"):

    for cycles < effort:
        M left-to-right, D right-to-left      (eliminate)
        A, CA, R, S                           (reshape)
        M left-to-right, D right-to-left      (eliminate)

``optimize`` has this structure; each rule is one pass over all nodes in
topological order. C, M left-to-right and I are done by ``Graph.maj`` (sorted
operands, structural hashing, majority axiom, canonical inverter placement),
so they hold after every pass.

The papers do not say to which nodes a reshaping rule is applied, how the two
variables of S are chosen, in which order nodes are visited, or whether a
result that got larger is undone, and the authors' tool is not public. These
are therefore choices of this project (reshaping is meant "to locally
increase the number of common inputs/variables to MIG nodes", and S is said
to inflate the graph temporarily):

- D right-to-left is applied when it removes a node.
- A and CA are applied when they remove a node, or when they add none and the
  operand moved into the inner node has more inputs in common with the inner
  node's other operands than the operand moved out.
- R replaces x in the whole cone of z (shared nodes are duplicated) and is
  applied when it removes a node.
- S is applied to a sub-circuit with at most three inputs (the size of the
  SIMDRAM example; enumerated with ``majgraph._cuts``). Every ordered pair of
  its inputs is tried, the result is reduced with the other rules, and the
  smallest form is kept if it is smaller than the sub-circuit. In the graph it
  is applied when it adds no more nodes than it frees; adding as many as it
  frees is allowed because it can expose a later reduction (in the textbook
  full adder the carry must be rewritten before the sum can share it).
- The smallest graph seen at the end of a cycle is returned.
- Node counts of a candidate are estimated locally: an operand node used only
  by the node being rewritten is freed, a node that already exists costs 0.

``optimize_blocks`` runs the same algorithm separately on consecutive blocks
of the graph (the steps of the described operation), as SIMDRAM optimizes
each operation's own graph; signals from other blocks are treated as inputs.
5-input majority nodes are copied through unchanged.
"""

from bisect import bisect_right

from .majgraph import CONST1, Graph, _cuts

RULES = ("M", "D_R2L", "A", "CA", "R", "S")


def _peek(graph, lits):
    """Literal ``graph.maj(*lits)`` would return without creating a node, else None."""
    a, b, c = lits = tuple(sorted(lits))
    if a == b or b == c:
        return b
    if a ^ 1 == b:
        return c
    if b ^ 1 == c:
        return a
    flip = 0
    signals = [lit for lit in lits if lit > CONST1]
    inverted = 2 * sum(lit & 1 for lit in signals)
    if inverted > len(signals) or (inverted == len(signals) and CONST1 in lits):
        lits, flip = tuple(sorted(lit ^ 1 for lit in lits)), 1
    found = graph._hash.get(("maj", lits))
    return None if found is None else found ^ flip


def _fanout(graph, outputs, live):
    fanout = [0] * len(graph.nodes)
    for node in live:
        record = graph.nodes[node]
        if record[0] == "maj":
            for lit in record[1]:
                fanout[lit >> 1] += 1
    for lit in outputs:
        fanout[lit >> 1] += 1
    return fanout


def _fanins(graph, lit):
    record = graph.nodes[lit >> 1]
    nodes = {lit >> 1}
    if record[0] == "maj":
        nodes.update(o >> 1 for o in record[1])
    nodes.discard(0)
    return nodes


def _candidates(new, lits, rule):
    """Yield (inner triples, outer builder, dropped operand nodes, (moved in, moved out, others))."""
    nodes = new.nodes
    ops = []
    for lit in lits:
        record = nodes[lit >> 1]
        if record[0] == "maj" and len(record[1]) == 3:
            ops.append(tuple(o ^ (lit & 1) for o in record[1]))     # rule I
        else:
            ops.append(None)
    if rule == "D_R2L":
        for i, j, k in ((0, 1, 2), (0, 2, 1), (1, 2, 0)):
            if ops[i] is None or ops[j] is None:
                continue
            z = lits[k]
            for s in range(3):
                u = ops[i][s]
                pair = ops[i][:s] + ops[i][s + 1:]
                for t in range(3):
                    if ops[j][:t] + ops[j][t + 1:] == pair:
                        x, y = pair
                        yield ([(u, ops[j][t], z)], lambda inner, x=x, y=y: (x, y, inner[0]),
                               (lits[i] >> 1, lits[j] >> 1), None)
        return
    for i in range(3):
        if ops[i] is None:
            continue
        w, (p, q) = ops[i], lits[:i] + lits[i + 1:]
        dropped = (lits[i] >> 1,)
        for x, u in ((p, q), (q, p)):
            if rule == "A" and u in w:
                s = w.index(u)
                rest = w[:s] + w[s + 1:]
                for y, z in (rest, rest[::-1]):
                    yield ([(y, u, x)], lambda inner, z=z, u=u: (z, u, inner[0]), dropped,
                           (x, z, (y, u)))
            if rule == "CA" and u ^ 1 in w:
                s = w.index(u ^ 1)
                rest = w[:s] + w[s + 1:]
                yield ([w[:s] + (x,) + w[s + 1:]], lambda inner, x=x, u=u: (x, u, inner[0]),
                       dropped, (x, u, rest))


def _local(new, lits, rule, refs):
    """Best D right-to-left, A or CA move for M(lits): (inner triples, outer builder, dropped)."""
    best = None
    for inners, outer, dropped, moved in _candidates(new, lits, rule):
        cost, inner_lits, used = 0, [], set()
        for triple in inners:
            lit = _peek(new, triple)
            if lit is None:
                cost += 1
            else:
                used.add(lit >> 1)
            inner_lits.append(lit)
        if None in inner_lits:
            cost += 1
        else:
            lit = _peek(new, outer(inner_lits))
            if lit is None:
                cost += 1
            else:
                used.add(lit >> 1)
        gain = 1 + sum(1 for d in set(dropped) if refs[d] == 1 and d not in used) - cost
        if gain == 0 and moved is not None:
            into, out, others = moved
            common = {o >> 1 for o in others} - {0}
            if len(_fanins(new, into) & common) <= len(_fanins(new, out) & common):
                continue
        elif gain <= 0:
            continue
        if best is None or gain > best[0]:
            best = (gain, inners, outer, dropped)
    return best and best[1:]


def _dependents(graph, live):
    """Per node, the set of nodes in its cone (itself included), as a bit mask."""
    cone = [0] * len(graph.nodes)
    for node, record in enumerate(graph.nodes):
        if node in live:
            cone[node] = 1 << node
            if record[0] == "maj":
                for lit in record[1]:
                    cone[node] |= cone[lit >> 1]
    return cone


def _relevance(graph, node, mapped, new, cones, fanout):
    """Best rule-R move for ``node``: (gain, x, y, z operand literals of ``graph``, cone nodes)."""
    best = None
    record = graph.nodes[node][1]
    for ix, iy, iz in ((0, 1, 2), (1, 0, 2), (0, 2, 1), (2, 0, 1), (1, 2, 0), (2, 1, 0)):
        x, y, z = record[ix], record[iy], record[iz]
        xn, zn = x >> 1, z >> 1
        if xn == 0 or xn == zn or xn == y >> 1 or not (cones[zn] >> xn) & 1:
            continue
        if graph.nodes[zn][0] != "maj":
            continue
        members = [n for n in range(xn + 1, zn + 1) if (cones[zn] >> n) & 1 and (cones[n] >> xn) & 1]
        if any(len(graph.nodes[n][1]) != 3 for n in members):
            continue
        result, cost, used = _substitute(graph, node, (x, y, z), members, mapped, new, False)
        freed = _freed(graph, node, members, fanout)
        gain = sum(1 for n in freed if mapped.get(n, 0) >> 1 not in used) - cost
        if gain > 0 and (best is None or gain > best[0]):
            best = (gain, (x, y, z), members)
    return best


def _substitute(graph, node, operands, members, mapped, new, create):
    """M(x, y, z[x/!y]) in ``new``. Returns (literal or None, nodes to add, nodes used)."""
    x, y, z = operands
    value = {x >> 1: mapped[y >> 1] ^ (y & 1) ^ 1 ^ (x & 1)}
    cost, used = 0, set()

    def make(lits):
        nonlocal cost
        if create:
            return new.maj(*lits)
        found = None if None in lits else _peek(new, lits)
        if found is None:
            cost += 1
        else:
            used.add(found >> 1)
        return found

    def literal(lit):
        base = value[lit >> 1] if lit >> 1 in value else mapped[lit >> 1]
        return None if base is None else base ^ (lit & 1)

    for member in members:
        value[member] = make([literal(lit) for lit in graph.nodes[member][1]])
    value.pop(x >> 1)
    return make([literal(x), literal(y), literal(z)]), cost, used


def _cone(graph, root, leaves):
    """Sub-circuit of ``root`` over ``leaves``: (structure key, its nodes) or None.

    The key lists the nodes in topological order (root last); each operand is
    ("L", leaf index, inverted), ("N", node index, inverted) or ("C", 0, inverted)."""
    index = {leaf: i for i, leaf in enumerate(leaves)}
    order, seen, stack = [], set(), [(root, False)]
    while stack:
        node, done = stack.pop()
        if done:
            order.append(node)
            continue
        if node in seen:
            continue
        seen.add(node)
        record = graph.nodes[node]
        if record[0] != "maj" or len(record[1]) != 3:
            return None
        stack.append((node, True))
        for lit in record[1]:
            child = lit >> 1
            if child and child not in index and child not in seen:
                stack.append((child, False))
    place = {node: i for i, node in enumerate(order)}
    key = []
    for node in order:
        operands = []
        for lit in graph.nodes[node][1]:
            child = lit >> 1
            if child == 0:
                operands.append(("C", 0, lit & 1))
            elif child in index:
                operands.append(("L", index[child], lit & 1))
            else:
                operands.append(("N", place[child], lit & 1))
        key.append(tuple(operands))
    return (len(leaves), tuple(key)), order


def _build(graph, key, leaf_lits):
    values = []
    for operands in key[1]:
        lits = [(leaf_lits[i] if kind == "L" else values[i] if kind == "N" else 0) ^ inv
                for kind, i, inv in operands]
        values.append(graph.maj(*lits))
    return values[-1]


_RECIPES = {}


def _recipe(key):
    """Smallest form of the sub-circuit ``key`` found by move S, as (graph, output,
    MAJ nodes), or None when no pair of inputs gives fewer nodes than the original."""
    if key in _RECIPES:
        return _RECIPES[key]
    count = key[0]

    def fresh():
        g = Graph()
        return g, [g.input(f"x{i}") for i in range(count)]

    g, xs = fresh()
    best = (None, None, sum(g.count([_build(g, key, xs)]).values()))
    for v in range(count):
        for u in range(count):
            if u == v:
                continue
            g, xs = fresh()
            same = _build(g, key, xs[:v] + [xs[u]] + xs[v + 1:])
            opposite = _build(g, key, xs[:v] + [xs[u] ^ 1] + xs[v + 1:])
            out = g.maj(xs[v], g.maj(xs[v] ^ 1, same, xs[u]),
                        g.maj(xs[v] ^ 1, opposite, xs[u] ^ 1))
            g, (out,), _ = optimize(g, [out], substitution=False)
            size = sum(g.count([out]).values())
            if size < best[2]:
                best = (g, out, size)
    _RECIPES[key] = None if best[0] is None else best
    return _RECIPES[key]


def _replay(recipe, leaf_lits, new, create):
    """Rebuild ``recipe`` in ``new``. Returns (literal or None, nodes to add, nodes used)."""
    g, out, _ = recipe
    live = g.reachable([out])
    value, cost, used = {0: 0}, 0, set()
    for node, record in enumerate(g.nodes):
        if node not in live:
            continue
        if record[0] == "in":
            value[node] = leaf_lits[int(record[1][1:])]
        elif record[0] == "maj":
            lits = [None if value[lit >> 1] is None else value[lit >> 1] ^ (lit & 1)
                    for lit in record[1]]
            if create:
                value[node] = new.maj(*lits)
                continue
            found = None if None in lits else _peek(new, lits)
            value[node] = found
            if found is None:
                cost += 1
            else:
                used.add(found >> 1)
    result = value[out >> 1]
    return (None if result is None else result ^ (out & 1)), cost, used


def _freed(graph, root, nodes, fanout):
    """Nodes of the sub-circuit used only inside it (they die when ``root`` is replaced)."""
    inside, taken, freed, stack = set(nodes), {}, {root}, [root]
    while stack:
        for lit in graph.nodes[stack.pop()][1]:
            child = lit >> 1
            if child in inside and child not in freed:
                taken[child] = taken.get(child, 0) + 1
                if taken[child] == fanout[child]:
                    freed.add(child)
                    stack.append(child)
    return freed


def _pass(graph, outputs, rule, applied):
    """One pass of ``rule`` (None: copy only). Returns (new graph with ``origin``, outputs, moves)."""
    live = graph.reachable(outputs)
    fanout = _fanout(graph, outputs, live)
    cuts = _cuts(graph) if rule == "S" else None
    cones = _dependents(graph, live) if rule == "R" else None
    new = Graph()
    new.origin = [0]
    mapped = {0: 0}
    refs = [0]                  # estimated uses of each new node
    for node, record in enumerate(graph.nodes):
        if record[0] == "in":
            mapped[node] = new.input(record[1])
            new.origin.append(node)
            refs.append(fanout[node])
    kept = 0

    def grow(node, uses=0):
        missing = len(new.nodes) - len(new.origin)
        if missing:
            new.origin.extend([node] * missing)
            refs.extend([uses] * missing)

    for node, record in enumerate(graph.nodes):
        if record[0] != "maj" or node not in live:
            continue
        lits = tuple(mapped[lit >> 1] ^ (lit & 1) for lit in record[1])
        first = len(new.nodes)
        result = new.maj(*lits) if len(lits) != 3 else _peek(new, lits)
        if result is not None:
            if len(lits) == 3 and result >> 1 in (lit >> 1 for lit in lits):
                applied["M"] += 1
        elif rule in ("D_R2L", "A", "CA"):
            move = _local(new, lits, rule, refs)
            if move:
                inners, outer, dropped = move
                inner_lits = [new.maj(*triple) for triple in inners]
                grow(node)
                result = new.maj(*outer(inner_lits))
                for d in dropped:
                    refs[d] -= 1
                for lit in inner_lits:
                    refs[lit >> 1] += 1
                kept += 1
        elif rule == "R":
            move = _relevance(graph, node, mapped, new, cones, fanout)
            if move:
                result = _substitute(graph, node, move[1], move[2], mapped, new, True)[0]
                kept += 1
        elif rule == "S":
            move = None
            for leaves in cuts[node]:
                if len(leaves) < 2 or leaves == (node,):
                    continue
                cone = _cone(graph, node, leaves)
                recipe = cone and _recipe(cone[0])
                if not recipe:
                    continue
                leaf_lits = [mapped[leaf] for leaf in leaves]
                _, cost, used = _replay(recipe, leaf_lits, new, False)
                freed = _freed(graph, node, cone[1], fanout)
                gain = sum(1 for n in freed if mapped.get(n, 0) >> 1 not in used) - cost
                if gain >= 0 and (move is None or gain > move[0]):
                    move = (gain, recipe, leaf_lits)
            if move:
                result = _replay(move[1], move[2], new, True)[0]
                kept += 1
        if result is None:
            result = new.maj(*lits)
        grow(node)
        for created in range(first, len(new.nodes)):
            if created != result >> 1 and not refs[created]:
                refs[created] = 1
        mapped[node] = result
        refs[result >> 1] += fanout[node]
    return new, [mapped[lit >> 1] ^ (lit & 1) for lit in outputs], kept


def _size(graph, outputs):
    return sum(graph.count(outputs).values())


def optimize(graph, outputs, rounds=3, substitution=True):
    """Algorithm 1 of Amaru et al. with ``rounds`` cycles (the paper's effort).

    Returns (new_graph, new_outputs, stats). ``new_graph.origin[i]`` is the node
    of ``graph`` that new node ``i`` was created for. ``substitution=False``
    leaves rule S out. The live MAJ node count never increases.
    """
    applied = {rule: 0 for rule in RULES}
    state = {"graph": graph, "outputs": outputs, "origin": list(range(len(graph.nodes)))}

    def run(rule):
        new, new_outputs, moves = _pass(state["graph"], state["outputs"], rule, applied)
        state.update(graph=new, outputs=new_outputs,
                     origin=[state["origin"][o] for o in new.origin])
        if rule:
            applied[rule] += moves
        return moves

    def eliminate():
        total = 0
        while True:
            moves = run("D_R2L")
            total += moves
            if not moves:
                return total

    before = _size(graph, outputs)
    run(None)
    best = (_size(state["graph"], state["outputs"]), dict(state), dict(applied))
    done = 0
    for _ in range(rounds):
        done += 1
        moves = eliminate()
        for rule in ("A", "CA", "R") + (("S",) if substitution else ()):
            moves += run(rule)
        moves += eliminate()
        size = _size(state["graph"], state["outputs"])
        if size < best[0]:
            best = (size, dict(state), dict(applied))
        if not moves:
            break
    size, state, applied = best
    final = state["graph"]
    final.origin = state["origin"]
    stats = {"before": before, "after": size, "rounds": done, "applied": applied}
    return final, state["outputs"], stats


_BLOCKS = {}


def optimize_blocks(graph, outputs, boundaries, rounds=3, substitution=True):
    """``optimize`` applied separately to the blocks of ``graph``.

    ``boundaries`` are node counts of ``graph`` (as ``len(graph.nodes)`` taken
    while the circuit was described); block k holds the nodes created between
    boundary k-1 and boundary k. A signal that comes from another block is an
    input of the block; a node used by another block or by ``outputs`` is an
    output of the block. Same return value as ``optimize``.
    """
    boundaries = sorted(set(boundaries))
    live = graph.reachable(outputs)
    block_of = lambda node: bisect_right(boundaries, node)
    external = {lit >> 1 for lit in outputs}
    members = {}
    for node in sorted(live):
        record = graph.nodes[node]
        if record[0] != "maj":
            continue
        members.setdefault(block_of(node), []).append(node)
        for lit in record[1]:
            if block_of(lit >> 1) != block_of(node):
                external.add(lit >> 1)

    new = Graph()
    new.origin = [0]
    mapped = {0: 0}
    for node, record in enumerate(graph.nodes):
        if record[0] == "in":
            mapped[node] = new.input(record[1])
            new.origin.append(node)
    applied = {rule: 0 for rule in RULES}
    distinct = set()
    for block in sorted(members):
        nodes = members[block]
        place = {node: i for i, node in enumerate(nodes)}
        leaves, key = {}, []
        for node in nodes:
            operands = []
            for lit in graph.nodes[node][1]:
                child = lit >> 1
                if child == 0:
                    operands.append(("C", 0, lit & 1))
                elif child in place:
                    operands.append(("N", place[child], lit & 1))
                else:
                    operands.append(("L", leaves.setdefault(child, len(leaves)), lit & 1))
            key.append(tuple(operands))
        wanted = tuple(place[node] for node in nodes if node in external)
        key = (len(leaves), tuple(key), wanted, rounds, substitution)
        if key not in _BLOCKS:
            sub = Graph()
            xs = [sub.input(f"x{i}") for i in range(len(leaves))]
            values, made = [], {}
            for index, operands in enumerate(key[1]):
                lit = sub.maj(*((xs[i] if kind == "L" else values[i] if kind == "N" else 0) ^ inv
                                for kind, i, inv in operands))
                values.append(lit)
                made.setdefault(lit >> 1, index)
            result, outs, stats = optimize(sub, [values[i] for i in wanted], rounds, substitution)
            _BLOCKS[key] = (result, outs, stats["applied"],
                            [made.get(o, 0) for o in result.origin])
        distinct.add(key)
        result, outs, block_applied, origin = _BLOCKS[key]
        for rule, count in block_applied.items():
            applied[rule] += count
        leaf_lits = [mapped[leaf] for leaf in leaves]       # insertion order = input index
        value = {0: 0}
        for index in sorted(result.reachable(outs)):
            record = result.nodes[index]
            if record[0] == "in":
                value[index] = leaf_lits[int(record[1][1:])]
            elif record[0] == "maj":
                value[index] = new.maj(*(value[lit >> 1] ^ (lit & 1) for lit in record[1]))
                missing = len(new.nodes) - len(new.origin)
                new.origin.extend([nodes[origin[index]]] * missing)
        for position, lit in zip(wanted, outs):
            mapped[nodes[position]] = value[lit >> 1] ^ (lit & 1)
    new_outputs = [mapped[lit >> 1] ^ (lit & 1) for lit in outputs]
    stats = {"before": _size(graph, outputs), "after": _size(new, new_outputs),
             "rounds": rounds, "applied": applied, "blocks": len(members),
             "distinct blocks": len(distinct)}
    return new, new_outputs, stats
