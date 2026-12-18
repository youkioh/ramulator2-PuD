"""Baseline circuit -> MAJ3/NOT graph -> MAJ5 substitution -> primitive sequence.

Exploratory; existing profiles are unchanged. Stages:

1. A gate-level circuit (AND/OR/NOT/XOR) is entered through ``Graph``. AND and
   OR are substituted by ``MAJ3(x, y, 0)`` / ``MAJ3(x, y, 1)`` (SIMDRAM Step 1,
   part 1); inverters are edge attributes. On construction only the majority
   axiom ``M(x, x, z) = x``, ``M(x, !x, z) = z`` and inverter propagation
   ``!M(x, y, z) = M(!x, !y, !z)`` (as a canonical form with the fewest
   inverted operands) are applied.
2. ``rewrite`` replaces small cones by cut matching (cuts of at most three
   leaves, compared by truth table):
   - a cone computing a (possibly inverted) leaf, constant, AND or MAJ3 of
     its leaves becomes that single node (node reduction);
   - XOR3(a, b, c) becomes ``MAJ5(a, b, c, !m, !m)`` with ``m = MAJ3(a, b, c)``
     (the minimal majority full adder; Amaru et al., "A Sound and Complete
     Axiomatization of Majority-n Logic"), only where the circuit also
     computes that MAJ3, i.e. at a full adder;
   - any other XOR2(a, b) becomes the same form with ``c = 0``.
3. ``emit`` walks the graph in topological order and writes primitives with no
   optimization: every operand of a node is copied to fresh rows first. An
   inverted value used by more than one node is produced once (RowCopy, NOT)
   and copied at each use; one used by a single node is produced in place
   (RowCopy then NOT / NOT_COPY). With ``full_adder``
   the MAJ3/MAJ5 pair of a full adder is emitted as PRADA's sequence
   (multi-destination copies, TRA, NOT_COPY, 5RA) instead of two
   independent nodes.

Temporary rows are then assigned by the existing interval allocator
(``lower_to_physical``).
"""

from itertools import product

from .core import Builder

CONST0, CONST1 = 0, 1


class Graph:
    """MAJ3/MAJ5 graph with inverted edges. A literal is ``2 * node + inverted``."""

    def __init__(self):
        self.nodes = [("const",)]
        self._hash = {}
        self.inputs = []

    def input(self, name):
        self.nodes.append(("in", name))
        self.inputs.append(name)
        return 2 * (len(self.nodes) - 1)

    def maj(self, *lits):
        lits = tuple(sorted(lits))
        if len(lits) == 3:
            a, b, c = lits
            if a == b or b == c:
                return b
            if a ^ 1 == b:
                return c
            if b ^ 1 == c:
                return a
            # Inverter propagation !M(x,y,z) = M(!x,!y,!z), used as a canonical form
            # with the fewest inverted operands (ties: the AND form, constant 0).
            signals = [lit for lit in lits if lit > CONST1]
            inverted = 2 * sum(lit & 1 for lit in signals)
            if inverted > len(signals) or (inverted == len(signals) and CONST1 in lits):
                return self.maj(*(lit ^ 1 for lit in lits)) ^ 1
        key = ("maj", lits)
        if key not in self._hash:
            self.nodes.append(key)
            self._hash[key] = 2 * (len(self.nodes) - 1)
        return self._hash[key]

    @staticmethod
    def NOT(a):
        return a ^ 1

    def AND(self, a, b):
        return self.maj(a, b, CONST0)

    def OR(self, a, b):
        return self.maj(a, b, CONST1)

    def XOR(self, a, b):
        return self.AND(self.OR(a, b), self.NOT(self.AND(a, b)))

    def MUX(self, select, yes, no):
        return self.OR(self.AND(select, yes), self.AND(self.NOT(select), no))

    def full_adder(self, a, b, c):
        """Textbook gate-level full adder: returns (sum, carry)."""
        half = self.XOR(a, b)
        return self.XOR(half, c), self.OR(self.AND(a, b), self.AND(c, half))

    def count(self, outputs):
        live = self.reachable(outputs)
        return {k: sum(1 for i in live if self.nodes[i][0] == "maj" and len(self.nodes[i][1]) == k)
                for k in (3, 5)}

    def reachable(self, outputs):
        seen, stack = set(), [lit >> 1 for lit in outputs]
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            if self.nodes[node][0] == "maj":
                stack.extend(lit >> 1 for lit in self.nodes[node][1])
        return seen


def _cuts(graph, limit=64):
    """Per node: {sorted leaf tuple: truth table over those leaves}, at most three leaves."""
    cuts = [{(): 0}]
    for node, record in enumerate(graph.nodes[1:], start=1):
        own = {(node,): 0b10}
        if record[0] == "maj" and len(record[1]) == 3:
            fanins = record[1]
            options = [list(cuts[lit >> 1].items()) for lit in fanins]
            for combo in product(*options):
                leaves = tuple(sorted(set().union(*(c[0] for c in combo))))
                if len(leaves) > 3 or leaves in own:
                    continue
                table = 0
                for assignment in range(1 << len(leaves)):
                    ones = 0
                    for (sub, sub_table), lit in zip(combo, fanins):
                        index = sum(((assignment >> leaves.index(leaf)) & 1) << j
                                    for j, leaf in enumerate(sub))
                        ones += ((sub_table >> index) & 1) ^ (lit & 1)
                    table |= (ones >= 2) << assignment
                own[leaves] = table
                if len(own) > limit:
                    break
        cuts.append(own)
    return cuts


def _table(function, variables):
    return sum(function(*(((i >> j) & 1) for j in range(variables))) << i
               for i in range(1 << variables))


_MAJ3 = {}
for _pa, _pb, _pc, _po in product((0, 1), repeat=4):
    _MAJ3.setdefault(_table(lambda a, b, c: ((a ^ _pa) + (b ^ _pb) + (c ^ _pc) >= 2) ^ _po, 3),
                     (_pa, _pb, _pc, _po))
_AND2 = {}
for _pa, _pb, _po in product((0, 1), repeat=3):
    _AND2.setdefault(_table(lambda a, b: ((a ^ _pa) & (b ^ _pb)) ^ _po, 2), (_pa, _pb, _po))
_XOR3 = {0x96: 0, 0x69: 1}
_XOR2 = {0b0110: 0, 0b1001: 1}


def rewrite(graph, outputs, matchers=("maj3", "xor3", "xor2", "and2"), carry="first"):
    """Stage 2: node reduction and MAJ5 substitution. Returns (new graph, new outputs).

    ``matchers`` is the order in which the functions of a node are tried. An XOR of three
    signals becomes MAJ5(x, y, z, !m, !m) with m a MAJ3 over the same signals; when the graph
    has several such MAJ3 nodes (different input polarities), ``carry`` selects the first one
    ("first") or the one with the most uses ("shared": the carry of a full adder, which the
    next bit also uses, rather than a node that only the sum uses; ties: the one with the
    fewest inverted inputs)."""
    cuts = _cuts(graph)
    new = Graph()
    new.origin = [0]        # new node -> the original node whose rewrite created it
    mapped = {0: CONST0}

    uses = [0] * len(graph.nodes)
    if carry == "shared":
        for node in graph.reachable(outputs):
            if graph.nodes[node][0] == "maj":
                for lit in graph.nodes[node][1]:
                    uses[lit >> 1] += 1
        for lit in outputs:
            uses[lit >> 1] += 1
    carry_polarity, carry_uses = {}, {}     # leaf set -> input polarities of the MAJ3 over it
    for node, record in enumerate(graph.nodes[1:], start=1):
        for leaves, table in cuts[node].items():
            if len(leaves) == 3 and table in _MAJ3:
                polarity = _MAJ3[table][:3]
                rank = (uses[node], -sum(polarity)) if carry == "shared" else 0
                if leaves not in carry_polarity or rank > carry_uses[leaves]:
                    carry_polarity[leaves], carry_uses[leaves] = polarity, rank

    def xor_as_maj5(lits, polarity=(0, 0, 0)):
        """XOR of ``lits`` as MAJ5(x, y, z, !m, !m), m = MAJ3(x, y, z) kept a positive literal."""
        lits = [lit ^ p for lit, p in zip(lits, polarity)]
        flips = sum(polarity)
        carry = new.maj(*lits)
        if carry & 1:
            lits, carry, flips = [lit ^ 1 for lit in lits], carry ^ 1, flips + 3
        return new.maj(*lits, carry ^ 1, carry ^ 1) ^ (flips & 1)

    for node, record in enumerate(graph.nodes[1:], start=1):
        if record[0] == "in":
            mapped[node] = new.input(record[1])
            new.origin.append(node)
            continue
        candidates = [(leaves, table) for leaves, table in cuts[node].items() if leaves != (node,)]
        choice = None
        for leaves, table in candidates:
            lits = [mapped[leaf] for leaf in leaves]
            if len(leaves) == 0:
                choice = CONST0 ^ table
            elif len(leaves) == 1 and table in (0b10, 0b01):
                choice = lits[0] ^ (table == 0b01)
            if choice is not None:
                break
        if choice is None:
            for matcher in matchers:
                for leaves, table in candidates:
                    lits = [mapped[leaf] for leaf in leaves]
                    if matcher == "maj3" and len(leaves) == 3 and table in _MAJ3:
                        pa, pb, pc, po = _MAJ3[table]
                        choice = new.maj(lits[0] ^ pa, lits[1] ^ pb, lits[2] ^ pc) ^ po
                    elif (matcher == "xor3" and len(leaves) == 3 and table in _XOR3
                          and leaves in carry_polarity):
                        choice = xor_as_maj5(lits, carry_polarity[leaves]) ^ _XOR3[table]
                    elif matcher == "and2" and len(leaves) == 2 and table in _AND2:
                        pa, pb, po = _AND2[table]
                        choice = new.maj(lits[0] ^ pa, lits[1] ^ pb, CONST0) ^ po
                    elif matcher == "xor2" and len(leaves) == 2 and table in _XOR2:
                        choice = xor_as_maj5([lits[0], lits[1], CONST0]) ^ _XOR2[table]
                    if choice is not None:
                        break
                if choice is not None:
                    break
        if choice is None:
            choice = new.maj(*(mapped[lit >> 1] ^ (lit & 1) for lit in record[1]))
        mapped[node] = choice
        new.origin.extend([node] * (len(new.nodes) - len(new.origin)))
    return new, [mapped[lit >> 1] ^ (lit & 1) for lit in outputs]


def emit(graph, outputs, *, full_adder=True, share_inverted=True, constants=("zero", "one")):
    """Stage 3: unoptimized primitive sequence in topological order."""
    builder = Builder(list(graph.inputs))
    builder.constants = {builder.zero: 0, **({builder.one: 1} if "one" in constants else {})}
    live = graph.reachable(outputs)
    row = {0: builder.zero}
    for node, record in enumerate(graph.nodes):
        if record[0] == "in":
            row[node] = record[1]

    def destroyable(lits):
        """Fresh rows holding each literal's value, in order (duplicates share one copy)."""
        rows = [None] * len(lits)
        groups = {}
        for position, lit in enumerate(lits):
            groups.setdefault(lit, []).append(position)
        for lit, positions in groups.items():
            if lit == CONST1:
                fresh = builder.copy_many(builder.one, len(positions))
            elif lit & 1 and inverted_uses.get(lit, 0) > 1:
                if lit not in inverted_row:      # make !v once, then copy it at each use
                    inverted_row[lit] = builder.copy(row[lit >> 1])
                    builder.emit("NOT", inverted_row[lit])
                fresh = builder.copy_many(inverted_row[lit], len(positions))
            elif lit & 1:
                first = builder.copy(row[lit >> 1])
                if len(positions) > 1:
                    fresh = [first] + builder.not_copy_many(first, len(positions) - 1)
                else:
                    builder.emit("NOT", first)
                    fresh = [first]
            else:
                fresh = builder.copy_many(row[lit >> 1], len(positions))
            for position, name in zip(positions, fresh):
                rows[position] = name
        return rows

    pairs = {}
    if full_adder:
        for node in sorted(live):
            record = graph.nodes[node]
            if record[0] == "maj" and len(record[1]) == 5:
                negated = [lit for lit in record[1] if record[1].count(lit) == 2]
                rest = tuple(sorted(lit for lit in record[1] if record[1].count(lit) == 1))
                if negated and negated[0] & 1 and len(rest) == 3:
                    carry = negated[0] >> 1
                    if graph.nodes[carry] == ("maj", rest) and carry not in pairs:
                        pairs[carry] = node
    paired_sums = set(pairs.values())
    inverted_uses, inverted_row = {}, {}
    if share_inverted:
        for node in live:
            record = graph.nodes[node]
            if record[0] == "maj" and node not in paired_sums:
                for lit in set(record[1]):
                    if lit & 1 and lit > CONST1:
                        inverted_uses[lit] = inverted_uses.get(lit, 0) + 1
    done = set()
    for node in sorted(live):
        record = graph.nodes[node]
        if record[0] != "maj" or node in done:
            continue
        builder.stage = f"node {node}"
        if node in pairs:                      # PRADA full-adder sequence
            a, b, c = record[1]
            ac, asum, bc, bsum, cc, csum = destroyable([a, a, b, b, c, c])
            builder.emit("TRA", ac, bc, cc)
            (nc,) = builder.not_copy_many(bc, 1)
            builder.emit("5RA", asum, bsum, csum, bc, nc)
            row[node], row[pairs[node]] = ac, asum
            done.add(pairs[node])
            continue
        rows = destroyable(list(record[1]))
        builder.emit("TRA" if len(rows) == 3 else "5RA", *rows)
        row[node] = rows[0]
    builder.stage = "output"
    finals, used = [], set()
    for lit in outputs:
        name = row[lit >> 1] if lit != CONST1 else builder.one
        protected = name in graph.inputs or name in (builder.zero, builder.one)
        if lit & 1 and lit != CONST1:
            name = builder.copy(name)
            builder.emit("NOT", name)
        elif protected or name in used:
            name = builder.copy(name)
        used.add(name)
        finals.append(name)
    builder.width = len(finals)
    builder.export("R", finals)
    return builder


def compile_circuit(describe, *, full_adder=True, rewrite_graph=True, share_inverted=True):
    """``describe(graph) -> output literals``; returns (builder, node counts)."""
    graph = Graph()
    outputs = describe(graph)
    before = graph.count(outputs)
    if rewrite_graph:
        graph, outputs = rewrite(graph, outputs)
    needs_one = any(CONST1 in graph.nodes[n][1] for n in graph.reachable(outputs)
                    if graph.nodes[n][0] == "maj") or CONST1 in outputs
    builder = emit(graph, outputs, full_adder=full_adder, share_inverted=share_inverted,
                   constants=("zero", "one") if needs_one else ("zero",))
    return builder, {"before": before, "after": graph.count(outputs)}


# ---- gate-level circuits -------------------------------------------------------

def ripple_add(graph, left, right, carry=CONST0):
    sums = []
    for a, b in zip(left, right):
        total, carry = graph.full_adder(a, b, carry)
        sums.append(total)
    return sums, carry


def int_add(width, out_width, *, signed=True):
    """Ripple-carry ``A + B`` (sign-extended to ``out_width`` when signed)."""
    def describe(graph):
        a = [graph.input(f"A{i}") for i in range(width)]
        b = [graph.input(f"B{i}") for i in range(width)]
        extend = (lambda bits: bits + [bits[-1] if signed else CONST0] * (out_width - width))
        return ripple_add(graph, extend(a), extend(b))[0][:out_width]
    return describe


def multiply_bits(graph, a, b, *, signed=False):
    """Column-compression multiplier (same column order as ``integer._build_multiply``).

    Unsigned operands may have different widths (``len(a) + len(b)`` result bits).
    """
    width, other = len(a), len(b)
    if signed and other != width:
        raise ValueError("equal operand widths required")
    columns = [[] for _ in range(width + other + 1)]
    result = []
    for bit in range(width + other):
        incoming = columns[bit]
        column = []
        for i in range(width):
            if 0 <= bit - i < other:
                term = graph.AND(a[i], b[bit - i])
                if signed and ((i == width - 1) != (bit - i == width - 1)):
                    term = graph.NOT(term)
                column.append(term)
        if signed and bit in (width, 2 * width - 1):
            column.append(CONST1)
        column.extend(incoming)
        while len(column) >= 3:
            total, carry = graph.full_adder(column.pop(0), column.pop(0), column.pop(0))
            column.append(total)
            columns[bit + 1].append(carry)
        if len(column) == 2:
            total, carry = graph.full_adder(column[0], column[1], CONST0)
            result.append(total)
            columns[bit + 1].append(carry)
        else:
            result.append(column[0] if column else CONST0)
    return result


def int_multiply(width, out_width, *, signed=True):
    def describe(graph):
        a = [graph.input(f"A{i}") for i in range(width)]
        b = [graph.input(f"B{i}") for i in range(width)]
        return multiply_bits(graph, a, b, signed=signed)[:out_width]
    return describe


def accumulate_bits(graph, acc, addend, out_width, *, sign_carry=False):
    """Signed ``acc + addend`` at ``out_width`` bits. With ``sign_carry`` the top
    addend bit is a sign that extends the addend and is also the carry-in
    (one's-complement term of the AMX-FP8 sum)."""
    left = acc + [acc[-1] if acc else CONST0] * (out_width - len(acc))
    body = addend[:-1] if sign_carry else addend
    right = body + [addend[-1]] * (out_width - len(body))
    return ripple_add(graph, left, right, addend[-1] if sign_carry else CONST0)[0]


def accumulate(acc_width, addend_width, out_width, *, sign_carry=False):
    def describe(graph):
        a = [graph.input(f"A{i}") for i in range(acc_width)]
        b = [graph.input(f"B{i}") for i in range(addend_width)]
        return accumulate_bits(graph, a, b, out_width, sign_carry=sign_carry)
    return describe


def fp8_mul_fixed_bits(graph, format_, left, right, mark=None):
    """AMX-FP8 ``convert_fp8_to_int64`` product: (mant_a * mant_b) << (e_count_a + e_count_b),
    XORed with the sign; the sign is the last bit (see ``widening_fp8``).

    ``mark(step)``, if given, is called after each step with the step's name
    (for attributing the nodes created so far; the graph is unaffected)."""
    from .widening_fp8 import field_width

    mark = mark or (lambda step: None)
    f, e = format_.fraction_bits, format_.exponent_bits
    operands = []
    for bits in (left, right):
        fraction, exponent, sign = bits[:f], bits[f:f + e], bits[-1]
        hidden = exponent[0]
        for bit in exponent[1:]:
            hidden = graph.OR(hidden, bit)
        mark("hidden bit")
        count = ripple_add(graph, exponent, [hidden] * e)[0]     # exp - 1, or 0 if exp == 0
        mark("exponent count")
        operands.append((fraction + [hidden], count, sign))
    value = multiply_bits(graph, operands[0][0], operands[1][0])
    mark("significand product")
    sums, carry = ripple_add(graph, operands[0][1], operands[1][1])
    mark("exponent sum")
    limit = field_width(format_)
    for k, enable in enumerate(sums + [carry]):
        step = 1 << k
        shifted = []
        for i in range(min(len(value) + step, limit)):
            keep = graph.AND(graph.NOT(enable), value[i]) if i < len(value) else CONST0
            move = graph.AND(enable, value[i - step]) if i >= step else CONST0
            shifted.append(graph.OR(keep, move))
        value = shifted
    mark("shift")
    sign = graph.XOR(operands[0][2], operands[1][2])
    result = [graph.XOR(bit, sign) for bit in value] + [sign]
    mark("sign")
    return result


def fp8_mul_fixed(format_):
    def describe(graph):
        a = [graph.input(f"A{i}") for i in range(format_.total_bits)]
        b = [graph.input(f"B{i}") for i in range(format_.total_bits)]
        return fp8_mul_fixed_bits(graph, format_, a, b)
    return describe


def fixed_to_fp32_bits(graph, bits, factor, mark=None):
    """Two's-complement fixed point (unit ``2**-factor``) -> binary32, round to nearest even.

    Follows ``convert_int128_to_fp32`` of the Intel AMX-FP8 pseudocode
    (319433-062, pp. 3-7..3-9): magnitude, normalize the leading one to the top
    bit, round at L/G/sticky (``RndAdd1 = G & (L | sticky)``), then
    ``exp = 127 + Jbit_position - factor + Ovf``. A zero input gives +0.
    The normalization is a binary search over shift distances (as in AritPIM).
    ``mark(step)``, if given, is called after each step with the step's name
    (as in ``fp8_mul_fixed_bits``; the graph is unaffected).
    """
    mark = mark or (lambda step: None)
    width = len(bits)
    sign = bits[-1]
    value = ripple_add(graph, [graph.XOR(bit, sign) for bit in bits], [CONST0] * width, sign)[0]
    mark("magnitude")
    if width < 26:                               # keep L, G and a sticky position
        value = [CONST0] * (26 - width) + value
    size = len(value)
    step = 1
    while step * 2 < size:
        step *= 2
    max_shift, kept = 2 * step - 1, {}
    while step:
        occupied = value[size - step]
        for bit in value[size - step + 1:]:
            occupied = graph.OR(occupied, bit)
        mark("leading-one search")
        value = [graph.MUX(occupied, value[i], value[i - step]) if i >= step
                 else graph.AND(occupied, value[i]) for i in range(size)]
        mark("normalization shift")
        kept[step] = occupied
        step //= 2
    nonzero = value[-1]
    mantissa = value[size - 24:]                 # L is mantissa[0]
    guard = value[size - 25]
    sticky = value[0]
    for bit in value[1:size - 25]:
        sticky = graph.OR(sticky, bit)
    round_up = graph.AND(guard, graph.OR(mantissa[0], sticky))
    mark("rounding decision")
    rounded, overflow = ripple_add(graph, mantissa, [CONST0] * 24, round_up)
    mark("rounding increment")
    # Jbit_position = (width - 1) - shift, and shift = max_shift - sum(kept steps)
    # in the padded frame of ``size`` bits whose top bit is original bit width-1.
    base = 127 - factor + (width - 1) - max_shift
    if not 0 <= base < 256:
        raise ValueError("exponent offset outside the binary32 field")
    offset = [CONST1 if (base >> i) & 1 else CONST0 for i in range(8)]
    distance = [kept.get(1 << i, CONST0) for i in range(8)]
    exponent = ripple_add(graph, offset, distance, overflow)[0]
    mark("result exponent")
    exponent = [graph.AND(nonzero, bit) for bit in exponent]
    result = rounded[:23] + exponent + [graph.AND(nonzero, sign)]
    mark("zero-result mask")
    return result


def fixed_to_fp32(width, factor):
    def describe(graph):
        return fixed_to_fp32_bits(graph, [graph.input(f"A{i}") for i in range(width)], factor)
    return describe


# ---- whole dot products as one operation ---------------------------------------

def int8_dot_product(d):
    """``sum_i Q_i * K_i`` of ``d`` INT8 pairs -> INT32 (``R0..R31``).

    Products are exact 16-bit values, the running sum uses the smallest width
    that cannot overflow at each step, and the final sum is sign-extended to
    the conventional INT32 result. Inputs are ``Q{i}_{bit}`` and ``K{i}_{bit}``.
    """
    from .widening import accumulation_steps

    def describe(graph):
        def product(i):
            q = [graph.input(f"Q{i}_{bit}") for bit in range(8)]
            k = [graph.input(f"K{i}_{bit}") for bit in range(8)]
            return multiply_bits(graph, q, k, signed=True)
        acc = product(0)
        for i, (_, out_width) in enumerate(accumulation_steps(d), start=1):
            acc = accumulate_bits(graph, acc, product(i), out_width)
        return acc + [acc[-1]] * (32 - len(acc))
    return describe


def fp8_dot_product(format_, d, mark=None):
    """Fused dot product of ``d`` FP8 pairs -> binary32 (``R0..R31``).

    Order of the Intel AMX-FP8 ``TDPBF8PS`` family: exact integer products,
    exact integer sum, one conversion to binary32 (round to nearest even).
    The final binary32 add into an existing destination is not included.
    ``mark(graph, step)``, if given, is called after each step ("inputs", the
    steps of ``fp8_mul_fixed_bits`` and ``fixed_to_fp32_bits``, and "integer sum";
    the graph is unaffected).
    """
    from .widening_fp8 import accumulation_steps

    def describe(graph):
        step = (lambda name: mark(graph, name)) if mark else None
        acc = []
        for i, (_, out_width) in enumerate(accumulation_steps(format_, d)):
            q = [graph.input(f"Q{i}_{bit}") for bit in range(format_.total_bits)]
            k = [graph.input(f"K{i}_{bit}") for bit in range(format_.total_bits)]
            if step:
                step("inputs")
            term = fp8_mul_fixed_bits(graph, format_, q, k, step)
            acc = accumulate_bits(graph, acc, term, out_width, sign_carry=True)
            if step:
                step("integer sum")
        return fixed_to_fp32_bits(graph, acc, 2 * (format_.bias + format_.fraction_bits - 1), step)
    return describe
