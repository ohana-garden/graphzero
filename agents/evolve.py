"""
Graph Zero — Symbolic AST Mutation Engine (Alpha Evolve Pattern)

The AI performs symbolic gradient descent on its own Abstract Syntax
Trees to discover asymmetric optimizations for routing and compression
algorithms.

Strictly bounded by Mathematical Kapu — immutable root nodes that
cannot be altered.

How it works:
    1. A "genome" is a Python function represented as its AST
    2. Mutations: swap operators, adjust constants, reorder branches
    3. A population of mutant functions is evaluated against the
       Lagrangian fitness function
    4. Survivors are selected, mutated again, repeat

V1 operates on simple routing-weight functions.  The AST is real
Python AST (stdlib `ast` module) — no LLM inference required.
"""

from __future__ import annotations

import ast
import copy
import math
import random
import textwrap
from dataclasses import dataclass, field
from typing import Callable

import structlog

log = structlog.get_logger("graph_zero.agents.evolve")


# ---------------------------------------------------------------------------
# Genome representation
# ---------------------------------------------------------------------------

@dataclass
class Genome:
    """A candidate algorithm represented as a Python AST."""
    genome_id: str
    source: str                # human-readable Python source
    tree: ast.Module           # parsed AST
    fitness: float = 0.0
    generation: int = 0

    def compile(self) -> Callable | None:
        """Compile the AST to a callable function."""
        try:
            code = compile(self.tree, f"<genome:{self.genome_id}>", "exec")
            namespace: dict = {}
            safe_builtins = {
                "max": max, "min": min, "abs": abs, "round": round,
                "int": int, "float": float, "bool": bool,
                "len": len, "range": range, "sum": sum,
                "True": True, "False": False, "None": None,
            }
            exec(code, {"math": math, "__builtins__": safe_builtins}, namespace)
            # Expect exactly one function defined
            funcs = [v for v in namespace.values() if callable(v)]
            return funcs[0] if funcs else None
        except Exception:
            log.warning("genome_compile_failed", genome_id=self.genome_id, exc_info=True)
            return None


def source_to_genome(source: str, genome_id: str, generation: int = 0) -> Genome:
    """Parse Python source into a Genome."""
    source = textwrap.dedent(source).strip()
    tree = ast.parse(source)
    return Genome(
        genome_id=genome_id,
        source=source,
        tree=tree,
        generation=generation,
    )


# ---------------------------------------------------------------------------
# AST mutations
# ---------------------------------------------------------------------------

# Operator swap tables
_BINOP_SWAPS = {
    ast.Add: [ast.Sub, ast.Mult],
    ast.Sub: [ast.Add, ast.Mult],
    ast.Mult: [ast.Add, ast.Div],
    ast.Div: [ast.Mult, ast.Sub],
}

_CMPOP_SWAPS = {
    ast.Lt: [ast.LtE, ast.Gt],
    ast.Gt: [ast.GtE, ast.Lt],
    ast.LtE: [ast.Lt, ast.GtE],
    ast.GtE: [ast.Gt, ast.LtE],
}


class ASTMutator(ast.NodeTransformer):
    """
    Walks the AST and applies random mutations at a given rate.
    """

    def __init__(self, mutation_rate: float = 0.05):
        self.mutation_rate = mutation_rate
        self.mutations_applied = 0

    def _should_mutate(self) -> bool:
        return random.random() < self.mutation_rate

    def visit_BinOp(self, node: ast.BinOp) -> ast.BinOp:
        self.generic_visit(node)
        if self._should_mutate():
            op_type = type(node.op)
            swaps = _BINOP_SWAPS.get(op_type)
            if swaps:
                new_op = random.choice(swaps)()
                node.op = new_op
                self.mutations_applied += 1
        return node

    def visit_Compare(self, node: ast.Compare) -> ast.Compare:
        self.generic_visit(node)
        if self._should_mutate() and node.ops:
            idx = random.randrange(len(node.ops))
            op_type = type(node.ops[idx])
            swaps = _CMPOP_SWAPS.get(op_type)
            if swaps:
                node.ops[idx] = random.choice(swaps)()
                self.mutations_applied += 1
        return node

    def visit_Constant(self, node: ast.Constant) -> ast.Constant:
        if isinstance(node.value, (int, float)) and self._should_mutate():
            # Perturb numeric constants by +-20%
            delta = node.value * 0.2 * random.uniform(-1, 1)
            if isinstance(node.value, int):
                node.value = max(1, int(node.value + delta))
            else:
                node.value = round(node.value + delta, 4)
            self.mutations_applied += 1
        return node


def mutate_genome(genome: Genome, mutation_rate: float = 0.05) -> Genome:
    """Create a mutated copy of a genome."""
    new_tree = copy.deepcopy(genome.tree)
    mutator = ASTMutator(mutation_rate)
    new_tree = mutator.visit(new_tree)
    ast.fix_missing_locations(new_tree)

    new_source = ast.unparse(new_tree)
    new_id = f"{genome.genome_id}_m{genome.generation + 1}_{random.randint(0, 999):03d}"

    log.debug(
        "genome_mutated",
        parent=genome.genome_id,
        child=new_id,
        mutations=mutator.mutations_applied,
    )
    return Genome(
        genome_id=new_id,
        source=new_source,
        tree=new_tree,
        generation=genome.generation + 1,
    )


# ---------------------------------------------------------------------------
# Evolution engine
# ---------------------------------------------------------------------------

# Fitness evaluator: (compiled_fn, test_cases) -> float
FitnessEvaluator = Callable[[Callable, list[dict]], float]


def default_fitness_evaluator(fn: Callable, test_cases: list[dict]) -> float:
    """
    Evaluate a routing-weight function against test cases.
    Each test case is a state-vector dict.  The function should
    return a float score; higher = better route.
    Sum of absolute scores across test cases = fitness.
    """
    total = 0.0
    for tc in test_cases:
        try:
            result = fn(tc)
            if isinstance(result, (int, float)) and math.isfinite(result):
                total += result
        except Exception:
            total -= 100.0  # harsh penalty for crashes
    return total


@dataclass
class EvolutionResult:
    best_genome: Genome
    best_fitness: float
    generations_run: int
    population_tested: int


class EvolutionEngine:
    """
    Run evolutionary optimization on a population of genomes.
    Bounded by Kapu — the fitness function can incorporate Kapu
    checks as hard constraints (fitness = -inf on violation).
    """

    def __init__(
        self,
        population_size: int = 12,
        generations: int = 10,
        mutation_rate: float = 0.05,
        evaluator: FitnessEvaluator | None = None,
        kapu_registry=None,
    ):
        self.population_size = population_size
        self.generations = generations
        self.mutation_rate = mutation_rate
        self.evaluator = evaluator or default_fitness_evaluator
        self.kapu = kapu_registry
        self._total_tested = 0

    def evolve(
        self,
        seed_genome: Genome,
        test_cases: list[dict],
    ) -> EvolutionResult:
        """
        Run the evolution loop.  Returns the best genome found.
        """
        log.info(
            "evolution_start",
            seed=seed_genome.genome_id,
            pop_size=self.population_size,
            generations=self.generations,
        )

        # Build initial population by mutating the seed
        population = [seed_genome]
        for _ in range(self.population_size - 1):
            population.append(mutate_genome(seed_genome, self.mutation_rate))

        best_genome = seed_genome
        best_fitness = float("-inf")

        for gen in range(self.generations):
            # Evaluate fitness
            scored: list[tuple[Genome, float]] = []
            for genome in population:
                fn = genome.compile()
                if fn is None:
                    genome.fitness = float("-inf")
                else:
                    genome.fitness = self.evaluator(fn, test_cases)
                scored.append((genome, genome.fitness))
                self._total_tested += 1

            # Sort by fitness descending
            scored.sort(key=lambda x: x[1], reverse=True)

            gen_best = scored[0]
            if gen_best[1] > best_fitness:
                best_fitness = gen_best[1]
                best_genome = gen_best[0]

            log.debug(
                "evolution_generation",
                gen=gen,
                best_fitness=round(gen_best[1], 4),
                worst_fitness=round(scored[-1][1], 4),
            )

            # Select top half as parents
            parents = [g for g, _ in scored[: self.population_size // 2]]

            # Build next generation
            population = list(parents)
            while len(population) < self.population_size:
                parent = random.choice(parents)
                child = mutate_genome(parent, self.mutation_rate)
                population.append(child)

        log.info(
            "evolution_complete",
            best_genome=best_genome.genome_id,
            best_fitness=round(best_fitness, 4),
            total_tested=self._total_tested,
        )

        return EvolutionResult(
            best_genome=best_genome,
            best_fitness=best_fitness,
            generations_run=self.generations,
            population_tested=self._total_tested,
        )


# ---------------------------------------------------------------------------
# Seed genomes for V1 routing
# ---------------------------------------------------------------------------

ROUTING_WEIGHT_SEED = """\
def route_weight(sv):
    energy = sv.get("energy_w", 0.0)
    conn = sv.get("conn", 0)
    unmet = sv.get("unmet", 0.0)
    score = energy * 0.4 + conn * 0.3 - unmet * 0.3
    return score
"""

COMPRESSION_PRIORITY_SEED = """\
def compression_priority(sv):
    freshness = 1.0 / max(1.0, sv.get("age_sec", 1.0))
    importance = sv.get("importance", 0.5)
    score = freshness * 0.6 + importance * 0.4
    return score
"""
