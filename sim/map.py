from dataclasses import dataclass
from sim import settings

@dataclass
class Location:
# one named place on the map
    name: str
    x: int
    y: int
    symbol: str

class WorldMap:
# grid and named places on it 
    def __init__(self) -> None:
        self.width = settings.MAP_WIDTH
        self.height = settings.MAP_HEIGHT
        self.locations: dict[str, Location] = {}
        for name, (x, y, symbol) in settings.PLACES.items():
            self.locations[name] = Location(name, x, y, symbol)

    def get(self, name: str) -> Location:
        return self.locations[name]
    
    def distance(self, name_a: str, name_b: str) -> int:
    # Manhattan distance in tiles: no diagonal walking on a grid.
        a = self.get(name_a)
        b = self.get(name_b)
        return abs(a.x - b.x) + abs(a.y - b.y)

    def walk_seconds(self, name_a: str, name_b: str) -> int:
        return self.distance(name_a, name_b) * settings.WALK_SECONDS_PER_TILE

    def render(self) -> str:
        grid = [["."] * self.width for _ in range(self.height)]
        for location in self.locations.values():
            grid[location.y][location.x] = location.symbol
        return "\n".join(" ".join(row) for row in grid)


if __name__ == "__main__":
    world_map = WorldMap()
    print(world_map.render())
    print("house -> forest:", world_map.distance("house", "forest"), "tiles,",
          world_map.walk_seconds("house", "forest") // 60, "minutes")