"""Compatibilité LangGraph.

En temps normal (requirements.txt installé), ce module ré-exporte simplement LangGraph :
    StateGraph, START, END, interrupt, Command, InMemorySaver, SqliteSaver (si disponible)

Si LangGraph n'est PAS installé (CI légère, machine sans accès réseau), un moteur de REPLI minimal
reproduit le sous-ensemble utilisé par MaintiDoc, avec la même sémantique :
  - nœuds + arêtes + arêtes conditionnelles, START / END, limite de récursion ;
  - réducteurs déclarés par Annotated[list, operator.add] ;
  - checkpointer par thread_id (mémoire ou SQLite) ;
  - interrupt(valeur) : le graphe s'arrête, l'état est sauvegardé ; Command(resume=décision) reprend
    le nœud interrompu, et interrupt() renvoie alors la décision.
Le code de l'agent est identique dans les deux cas : seul l'import change.
"""
from __future__ import annotations

import contextvars
import inspect
import operator  # noqa: F401  (utilisé par les annotations des états)
import pickle
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, get_type_hints

try:  # ------------------------------------------------------------------ vrai LangGraph
    from langgraph.graph import END, START, StateGraph  # type: ignore
    from langgraph.types import Command, interrupt  # type: ignore

    try:
        from langgraph.checkpoint.memory import InMemorySaver  # type: ignore
    except ImportError:  # anciennes versions
        from langgraph.checkpoint.memory import MemorySaver as InMemorySaver  # type: ignore

    BACKEND = "langgraph"

    def sqlite_checkpointer(path: Path):
        """Checkpointer persistant : une validation en attente survit à un redémarrage."""
        from langgraph.checkpoint.sqlite import SqliteSaver  # paquet langgraph-checkpoint-sqlite

        Path(path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False)
        return SqliteSaver(conn)

    def postgres_checkpointer(dsn: str):
        from langgraph.checkpoint.postgres import PostgresSaver  # paquet langgraph-checkpoint-postgres
        import psycopg

        conn = psycopg.connect(dsn, autocommit=True)
        saver = PostgresSaver(conn)
        saver.setup()
        return saver

except ImportError:  # -------------------------------------------------------- moteur de repli
    BACKEND = "minigraph"
    START, END = "__start__", "__end__"
    _resume: contextvars.ContextVar = contextvars.ContextVar("maintidoc_resume", default=None)

    class GraphInterrupt(Exception):
        def __init__(self, value: Any) -> None:
            super().__init__("interrupt")
            self.value = value

    @dataclass
    class Command:  # type: ignore[no-redef]
        resume: Any = None

    def interrupt(value: Any) -> Any:  # type: ignore[no-redef]
        box = _resume.get()
        if box is not None and "value" in box:
            return box.pop("value")
        raise GraphInterrupt(value)

    @dataclass
    class _Interrupt:
        value: Any

    @dataclass
    class _Task:
        name: str
        interrupts: list = field(default_factory=list)

    @dataclass
    class StateSnapshot:
        values: dict
        next: tuple
        tasks: list

    class InMemorySaver:  # type: ignore[no-redef]
        def __init__(self) -> None:
            self._data: dict[str, dict] = {}
            self._lock = threading.Lock()

        def put(self, thread_id: str, checkpoint: dict) -> None:
            with self._lock:
                self._data[thread_id] = pickle.loads(pickle.dumps(checkpoint))

        def get(self, thread_id: str) -> Optional[dict]:
            with self._lock:
                c = self._data.get(thread_id)
                return pickle.loads(pickle.dumps(c)) if c else None

    class _SqliteSaver(InMemorySaver):
        def __init__(self, path: Path) -> None:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(path), check_same_thread=False)
            self.conn.execute("CREATE TABLE IF NOT EXISTS checkpoints (thread_id TEXT PRIMARY KEY, data BLOB)")
            self._lock = threading.Lock()

        def put(self, thread_id: str, checkpoint: dict) -> None:
            with self._lock:
                self.conn.execute("INSERT OR REPLACE INTO checkpoints VALUES (?, ?)",
                                  (thread_id, pickle.dumps(checkpoint)))
                self.conn.commit()

        def get(self, thread_id: str) -> Optional[dict]:
            with self._lock:
                row = self.conn.execute("SELECT data FROM checkpoints WHERE thread_id = ?", (thread_id,)).fetchone()
            return pickle.loads(row[0]) if row else None

    def sqlite_checkpointer(path: Path):  # type: ignore[no-redef]
        return _SqliteSaver(path)

    def postgres_checkpointer(dsn: str):  # type: ignore[no-redef]
        raise RuntimeError("Checkpointer PostgreSQL : installez langgraph-checkpoint-postgres")

    class _Drawable:
        def __init__(self, graph: "StateGraph") -> None:
            self.g = graph

        def draw_mermaid(self) -> str:
            lines = ["graph TD;"]
            for a, b in self.g.edges:
                lines.append(f"    {a} --> {b};")
            for src, (_, targets) in self.g.branches.items():
                for t in targets:
                    lines.append(f"    {src} -.-> {t};")
            return "\n".join(lines)

    class _Compiled:
        def __init__(self, graph: "StateGraph", checkpointer) -> None:
            self.g, self.cp = graph, checkpointer or InMemorySaver()

        def get_graph(self) -> _Drawable:
            return _Drawable(self.g)

        def _merge(self, state: dict, update: Optional[dict]) -> dict:
            for k, v in (update or {}).items():
                red = self.g.reducers.get(k)
                state[k] = red(state.get(k) or [], v) if red and k in state else v
            return state

        def _call(self, name: str, state: dict, config: dict) -> Optional[dict]:
            fn = self.g.nodes[name]
            n_params = len(inspect.signature(fn).parameters)
            return fn(state, config) if n_params >= 2 else fn(state)

        def _next(self, name: str, state: dict) -> str:
            if name in self.g.branches:
                return self.g.branches[name][0](state)
            for a, b in self.g.edges:
                if a == name:
                    return b
            return END

        def invoke(self, inp: Any, config: Optional[dict] = None) -> dict:
            config = config or {}
            thread = config.get("configurable", {}).get("thread_id", "default")
            limit = config.get("recursion_limit", 25)
            if isinstance(inp, Command):
                ckpt = self.cp.get(thread)
                if not ckpt or not ckpt["next"]:
                    raise RuntimeError("Aucune interruption en attente pour ce thread")
                state, node, box = ckpt["values"], ckpt["next"][0], {"value": inp.resume}
            else:
                state, node, box = self._merge({}, dict(inp)), self._next(START, {}), None
            token = _resume.set(box)
            try:
                for _ in range(limit):
                    if node == END:
                        break
                    try:
                        update = self._call(node, state, config)
                    except GraphInterrupt as gi:
                        self.cp.put(thread, {"values": state, "next": (node,), "interrupts": [gi.value]})
                        return state
                    state = self._merge(state, update)
                    node = self._next(node, state)
                else:
                    raise RecursionError("Limite de récursion du graphe atteinte")
            finally:
                _resume.reset(token)
            self.cp.put(thread, {"values": state, "next": (), "interrupts": []})
            return state

        def get_state(self, config: dict) -> StateSnapshot:
            thread = config.get("configurable", {}).get("thread_id", "default")
            ckpt = self.cp.get(thread) or {"values": {}, "next": (), "interrupts": []}
            tasks = [_Task(n, [_Interrupt(v) for v in ckpt["interrupts"]]) for n in ckpt["next"]]
            return StateSnapshot(ckpt["values"], tuple(ckpt["next"]), tasks)

    class StateGraph:  # type: ignore[no-redef]
        def __init__(self, schema: type) -> None:
            self.nodes: dict[str, Callable] = {}
            self.edges: list[tuple[str, str]] = []
            self.branches: dict[str, tuple[Callable, list[str]]] = {}
            self.reducers: dict[str, Callable] = {}
            for name, hint in get_type_hints(schema, include_extras=True).items():
                for meta in getattr(hint, "__metadata__", ()):
                    if callable(meta):
                        self.reducers[name] = meta

        def add_node(self, name: str, fn: Callable) -> None:
            self.nodes[name] = fn

        def add_edge(self, a: str, b: str) -> None:
            self.edges.append((a, b))

        def add_conditional_edges(self, src: str, fn: Callable, targets: list[str]) -> None:
            self.branches[src] = (fn, list(targets))

        def compile(self, checkpointer=None) -> _Compiled:
            return _Compiled(self, checkpointer)
