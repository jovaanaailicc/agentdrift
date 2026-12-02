# Terminal display: the map with a letter for each agent, plus a status table.

from sim.world import World

# where to draw agents around a place, so several at one place don't overlap
OFFSETS = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)]

CLEAR_SCREEN = "\033[2J\033[H"   # ANSI codes: clear the terminal, cursor to top-left


def render_map(world: World) -> str:
    world_map = world.world_map
    grid = [["."] * world_map.width for _ in range(world_map.height)]

    for location in world_map.locations.values():
        grid[location.y][location.x] = location.symbol

    # count how many agents already stand at each place, to pick the next free offset
    used: dict[str, int] = {}
    for agent in world.agents:
        home = world_map.get(agent.place)
        index = used.get(agent.place, 0)
        used[agent.place] = index + 1
        dx, dy = OFFSETS[index % len(OFFSETS)]
        x = min(max(home.x + dx, 0), world_map.width - 1)
        y = min(max(home.y + dy, 0), world_map.height - 1)
        letter = agent.name[0]
        grid[y][x] = letter.lower() if agent.asleep else letter

    return "\n".join(" ".join(row) for row in grid)


def describe_action(agent) -> str:
    if agent.asleep:
        return "asleep"
    if agent.current is None:
        return "-"
    action = agent.current
    target = f" {action.target}" if action.target else ""
    minutes_done = agent.progress // 60
    minutes_total = agent.duration // 60
    return f"{action.name}{target} ({minutes_done}/{minutes_total} min)"


def render_status(world: World) -> str:
    hearth = world.hearth
    fire = f"burning, {hearth.wood} logs" if hearth.burning else f"out, {hearth.wood} logs"
    lines = [
        f"{world.clock}   fire: {fire}   storage: {world.storage.items}",
        "",
        f"{'name':<6}{'place':<12}{'hunger':>7}{'energy':>7}{'social':>7}   {'doing':<28}hands",
    ]
    for agent in world.agents:
        hands = {item: n for item, n in agent.carrying.items.items() if n > 0}
        lines.append(
            f"{agent.name:<6}{agent.place:<12}"
            f"{agent.hunger:>7.1f}{agent.energy:>7.1f}{agent.social:>7.1f}   "
            f"{describe_action(agent):<28}{hands or ''}"
        )
    return "\n".join(lines)


def show(world: World) -> None:
    print(CLEAR_SCREEN + render_map(world) + "\n\n" + render_status(world))


if __name__ == "__main__":
    from sim.action import Action
    from sim.world import create_world

    world = create_world()
    world.agents[1].place = "forest"
    world.agents[1].current = Action("chop")
    world.agents[1].progress = 600
    world.agents[1].duration = 1800
    world.agents[4].asleep = True

    print(render_map(world))
    print()
    print(render_status(world))

    text = render_map(world)
    assert text.count("B") >= 4          # Ben + 3 bushes
    assert "m" in text                    # Mia is asleep, so lowercase
    assert "chop (10/30 min)" in render_status(world)
    print("\ndisplay tests passed")
