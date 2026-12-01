from dataclasses import dataclass

from sim import settings
from sim.clock import SimClock
from sim.map import WorldMap
from sim.resources import Storage, Hearth, Bush, GardenPlot
from sim.agent import Agent

@dataclass
class World:
    clock: SimClock
    world_map: WorldMap
    storage: Storage
    hearth: Hearth
    bushes: dict[str, Bush]
    plots: list[GardenPlot]
    agents: list[Agent]


def create_world() -> World:
    storage = Storage()
    storage.add("seeds", settings.STORAGE_START_SEEDS)
    print("World created")
    return World(
        clock=SimClock(),
        world_map=WorldMap(),
        storage=storage,
        hearth=Hearth(),
        bushes={name: Bush(name) for name in settings.PLACES if name.endswith("_bush")},
        plots=[GardenPlot(i) for i in range(settings.GARDEN_PLOTS)],
        agents=[Agent(name, age) for name, age in settings.FAMILY],
    )

if __name__ == "__main__":
    create_world()