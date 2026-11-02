"""Tool rules and the registry's startup checks."""

from typing import Any

import pytest
from fakes import EchoArgs, Ran, make_agent, make_pack, make_tools
from pydantic import BaseModel, ValidationError

from redoubt.agents import AgentSpec, MemoryType, PackSpec, Registry, RegistryError, RoutingPolicy
from redoubt.tools import Tool, ToolResult


def handler(_: Any, __: EchoArgs) -> ToolResult:
    return ToolResult(data={})


def tool(name: str = "echo", effect: Any = "read", roles: Any = frozenset({"owner"})) -> Tool[Any]:
    return Tool(name, "A tool.", EchoArgs, effect, "household", roles, handler)


@pytest.mark.parametrize("effect", ["write", "delete", ""])
def test_a_tool_cannot_declare_a_write_effect(effect: str) -> None:
    with pytest.raises(ValueError, match="effect must be"):
        tool(effect=effect)


@pytest.mark.parametrize("name", ["Has Space", "UPPER", "", "1starts_with_digit", 'q"uote'])
def test_tool_names_are_restricted(name: str) -> None:
    with pytest.raises(ValueError, match="snake case"):
        tool(name=name)


@pytest.mark.parametrize("roles", [frozenset(), "owner", {"owner"}])
def test_a_tool_needs_a_frozenset_of_at_least_one_role(roles: Any) -> None:
    with pytest.raises(ValueError, match="no role"):
        tool(roles=roles)


def test_a_tool_only_accepts_known_roles() -> None:
    with pytest.raises(ValueError, match="roles must be"):
        tool(roles=frozenset({"admin"}))


def test_a_tool_only_accepts_known_scopes() -> None:
    with pytest.raises(ValueError, match="scope must be"):
        Tool("t", "d", EchoArgs, "read", "global", frozenset({"owner"}), handler)  # type: ignore[arg-type]


def test_a_tool_must_forbid_unknown_arguments() -> None:
    class Loose(BaseModel):
        text: str

    with pytest.raises(ValueError, match="extra='forbid'"):
        Tool("t", "d", Loose, "read", "household", frozenset({"owner"}), handler)  # type: ignore[arg-type]


def test_spec_shows_arguments_including_required() -> None:
    parameters = tool().spec().function.parameters
    assert set(parameters["properties"]) == {"text"}
    assert parameters["required"] == ["text"]


def test_invalid_arguments_never_reach_the_handler() -> None:
    ran: list[str] = []

    def spy(_: Any, __: EchoArgs) -> ToolResult:
        ran.append("ran")
        return ToolResult(data={})

    with pytest.raises(ValidationError):
        Tool("echo", "A tool.", EchoArgs, "read", "household", frozenset({"owner"}), spy).parse(
            {"wrong": 1}
        )
    assert ran == []


def registry_with(*agents: AgentSpec, **extra: Any) -> Registry:
    registry = Registry()
    registry.add_pack(make_pack(make_tools(Ran()), *agents, **extra))
    return registry


def agent(**changes: Any) -> AgentSpec:
    fields: dict[str, Any] = {
        "name": "helper",
        "pack": "notes",
        "description": "d",
        "instructions": "i",
        "tools": frozenset({"echo"}),
    }
    return AgentSpec(**(fields | changes))


def test_a_valid_pack_registers_and_tools_are_limited_to_the_agents_list() -> None:
    registry = registry_with(agent())
    found = registry.agent("helper")
    assert set(registry.tools_for(found)) == {"echo"}


def test_an_agent_cannot_use_a_tool_from_another_pack() -> None:
    registry = registry_with(agent())
    other_tool = tool(name="other_pack_tool")
    registry.add_pack(PackSpec(name="other", read_schema="other_read", tools=[other_tool]))
    with pytest.raises(RegistryError, match="outside its pack"):
        registry.add_pack(
            PackSpec(
                name="third",
                read_schema="third_read",
                agents=[agent(name="thief", pack="third", tools=frozenset({"other_pack_tool"}))],
            )
        )


def test_a_failed_pack_registers_nothing() -> None:
    registry = Registry()
    good = agent(name="good")
    bad = agent(name="bad", tools=frozenset({"nope"}))
    with pytest.raises(RegistryError):
        registry.add_pack(make_pack(make_tools(Ran()), good, bad))
    with pytest.raises(RegistryError, match="unknown agent"):
        registry.agent("good")
    with pytest.raises(RegistryError, match="unknown pack"):
        registry.pack("notes")


def test_a_pack_cannot_register_twice() -> None:
    registry = registry_with()
    with pytest.raises(RegistryError, match="already registered"):
        registry.add_pack(PackSpec(name="notes", read_schema="x"))


def test_agent_names_are_unique_across_packs() -> None:
    registry = registry_with(agent())
    with pytest.raises(RegistryError, match="another pack"):
        registry.add_pack(
            PackSpec(
                name="other",
                read_schema="o",
                tools=[tool()],
                agents=[agent(pack="other")],
            )
        )


def test_an_agent_must_name_its_own_pack() -> None:
    with pytest.raises(RegistryError, match="says pack"):
        registry_with(agent(pack="elsewhere"))


def test_unknown_memory_types_are_refused() -> None:
    with pytest.raises(RegistryError, match="memory types"):
        registry_with(agent(memory_reads=frozenset({"preference"})))
    registry_with(
        agent(memory_reads=frozenset({"preference"})),
        memory_types=[MemoryType("preference", shareable=True)],
    )


def test_api_route_needs_a_pack_with_synthetic_data() -> None:
    api_agent = agent(routing=RoutingPolicy(routes=("local", "api")))
    with pytest.raises(RegistryError, match="synthetic"):
        registry_with(api_agent)
    registry_with(api_agent, supports_synthetic=True)


@pytest.mark.parametrize("routes", [("API",), ("cloud",), ("local", "Api")])
def test_unknown_routes_are_refused(routes: Any) -> None:
    with pytest.raises(RegistryError, match="unknown routes"):
        registry_with(agent(routing=RoutingPolicy(routes=routes)), supports_synthetic=True)


def test_unknown_modes_are_refused() -> None:
    with pytest.raises(RegistryError, match="unknown mode"):
        registry_with(agent(mode="nonsense"))


def test_duplicate_tool_names_in_a_pack_are_refused() -> None:
    with pytest.raises(RegistryError, match="tool name twice"):
        Registry().add_pack(PackSpec(name="p", read_schema="r", tools=[tool(), tool()]))


def test_a_pack_cannot_redefine_a_builtin_tool() -> None:
    registry = Registry(builtin_tools=[tool()])
    with pytest.raises(RegistryError, match="built-in"):
        registry.add_pack(PackSpec(name="p", read_schema="r", tools=[tool()]))


def test_builtin_tools_are_available_to_an_agent_that_lists_them() -> None:
    registry = Registry(builtin_tools=[tool(name="builtin_tool")])
    spec = agent(name="a", pack="p", tools=frozenset({"builtin_tool"}))
    registry.add_pack(PackSpec(name="p", read_schema="r", agents=[spec]))
    assert set(registry.tools_for(spec)) == {"builtin_tool"}


def test_make_agent_helper_lists_all_tools() -> None:
    tools = make_tools(Ran())
    assert make_agent(tools).tools == frozenset(tools)
