"""Repack the validated v50 384x288 FP16 Swin-S plan for the Redmi MDLA.

The hashes scope this rewrite to a single export. New checkpoints or graph
layouts require a fresh on-device comparison before they can use it.
"""
import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

import nnapi as nn
from plan_tools import read

SOURCE_SHA = "0eabaca427073241cd5dde77c0ab3b2cf5155529fa260469e9fecf440f5de807"
RESULT_SHA = "d4dd0045b98ece1e9341abe5f00cdba14d95c1a5f64de4d515b8ecf12a1d8452"
GRID = (18144, 3, 4, 2)


def compact(graph):
    used = set(graph.outputs)
    for _, inputs, outputs in graph.ops:
        used.update(inputs)
        used.update(outputs)
    indices = sorted(used)
    remap = {v: i for i, v in enumerate(indices)}
    graph.values = [graph.values[v] for v in indices]
    graph.inputs = [remap[v] for v in graph.inputs if v in remap]
    graph.outputs = [remap[v] for v in graph.outputs]
    graph.ops = [(op, [remap[v] for v in ins], [remap[v] for v in outs])
                 for op, ins, outs in graph.ops]


def repack_offsets(graph):
    # Preserve row-major (query/head, level, sample, xy) order and the
    # DIV -> ADD -> MUL -> SUB rounding points. Only replicate constants.
    for i, (op, _, outputs) in enumerate(graph.ops):
        if op != nn.DIV or graph.values[outputs[0]][1] != GRID:
            continue
        block = graph.ops[i - 1:i + 4]
        if [row[0] for row in block] != [nn.RESHAPE, nn.DIV, nn.ADD, nn.MUL, nn.SUB]:
            raise ValueError("Unexpected sampling-offset block")
        shape = (1, GRID[0], GRID[1] * GRID[2], 2)
        x = graph.val(nn.TENSOR_FLOAT16, shape)
        replacement = [(nn.RESHAPE, [block[0][1][0], graph.i32(shape)], [x])]
        for (code, inputs, _), slot in zip(block[1:], (1, 0, 1, 1)):
            dtype, dims, data, binding = graph.values[inputs[slot]]
            array = np.frombuffer(data or graph.plan.initializers[binding], '<f2').reshape(dims)
            if code == nn.DIV:
                array = array.repeat(GRID[2], axis=2).reshape(1, 1, shape[2], 2)
            elif code == nn.ADD:
                array = array.reshape(1, GRID[0], 1, 2)
            y = graph.val(dtype, shape)
            constant = graph.val(dtype, array.shape, array.tobytes())
            operands = [constant, x] if slot == 0 else [x, constant]
            replacement.append((code, operands + [inputs[2]], [y]))
            x = y
        replacement.append((nn.RESHAPE, [x, graph.i32(GRID)], block[-1][2]))
        graph.ops[i - 1:i + 4] = replacement
        compact(graph)
        return 1
    return 0


def repack_slice(graph):
    # Slice one level for each query/head. Its four (x,y) pairs are contiguous.
    for i, (code, inputs, outputs) in enumerate(graph.ops):
        if code != nn.SLICE or graph.values[inputs[0]][1] != GRID:
            continue
        level = int(np.frombuffer(graph.values[inputs[1]][2], '<i4')[1])
        full = (1, GRID[0], GRID[1], GRID[2] * 2)
        part = (1, GRID[0], 1, GRID[2] * 2)
        x = graph.val(nn.TENSOR_FLOAT16, full)
        y = graph.val(nn.TENSOR_FLOAT16, part)
        graph.ops[i:i + 1] = [
            (nn.RESHAPE, [inputs[0], graph.i32(full)], [x]),
            (nn.SLICE, [x, graph.i32([0, 0, level, 0]), graph.i32(part)], [y]),
            (nn.RESHAPE, [y, graph.i32(graph.values[outputs[0]][1])], outputs),
        ]
        compact(graph)
        return 1
    return 0


def simplify_weights(graph):
    # SUB accepts one-sided broadcast on this MDLA. Keep the index TILE.
    users = Counter(v for _, inputs, _ in graph.ops for v in inputs)
    producers = {v: (code, ins) for code, ins, outs in graph.ops for v in outs}
    omit = set()
    tiles = relus = 0
    for i, (code, inputs, outputs) in enumerate(graph.ops):
        if code == nn.SUB and all(users[v] == 1 and producers.get(v, (None,))[0] == nn.TILE
                                  for v in inputs[:2]):
            omit.add(inputs[0])
            graph.ops[i] = (code, [producers[inputs[0]][1][0], *inputs[1:]], outputs)
            tiles += 1
        if code != nn.RELU or users[inputs[0]] != 1:
            continue
        add, args = producers[inputs[0]]
        if add != nn.ADD or producers.get(args[0], (None,))[0] != nn.MUL:
            continue
        if producers.get(producers[args[0]][1][0], (None,))[0] != nn.ABS:
            continue
        # NNAPI fused activation 1 is ReLU. Preserve max(0, 1 - abs(delta)).
        omit.add(inputs[0])
        graph.ops[i] = (nn.ADD, args[:2] + [graph.scalar_i32(1)], outputs)
        relus += 1
    if omit:
        graph.ops = [row for row in graph.ops if row[2][0] not in omit]
        compact(graph)
    return tiles, relus


def optimize(source, destination):
    if source.resolve() == destination.resolve():
        raise ValueError("Use a separate output file")
    if sha256(source.read_bytes()).hexdigest() != SOURCE_SHA:
        raise ValueError("Expected the validated v50 phone Swin-S plan")
    plan = read(source)
    counts = Counter()
    for graph in plan.subs[10:35]:
        counts['offsets'] += repack_offsets(graph)
        counts['slices'] += repack_slice(graph)
        tiles, relus = simplify_weights(graph)
        counts['tiles'] += tiles
        counts['relus'] += relus
    if counts != dict(offsets=6, slices=18, tiles=72, relus=72):
        raise ValueError(f"Unexpected rewrite counts {counts}")
    with TemporaryDirectory(dir=destination.parent) as tmp:
        candidate = Path(tmp) / "candidate.plan"
        plan.write(candidate)
        if sha256(candidate.read_bytes()).hexdigest() != RESULT_SHA:
            raise ValueError("Result differs from the Redmi-tested binary")
        candidate.replace(destination)
    print(dict(counts), RESULT_SHA)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    optimize(args.source, args.destination)
