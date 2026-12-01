from datetime import datetime, timedelta
from sim import settings

SECONDS_PER_DAY = 60 * 60 * 24

class SimClock: 
    def __init__(self):
        self.ticks = 0
        self.start_time = datetime.now()

    def advance(self):
        self.ticks += 1

    def seconds(self) -> int:
        return self.ticks * settings.TICK_SECONDS
    
    def day(self) -> int:
        return self.seconds() // SECONDS_PER_DAY + 1

    def now(self) -> datetime:
        return self.start_time + timedelta(seconds=self.seconds())

    def is_night(self) -> bool:
        hour = self.now().hour
        return (hour >= settings.NIGHT_START_HOUR or hour < settings.NIGHT_END_HOUR)

    def is_finished(self) -> bool:
        return self.day() > settings.SIM_DAYS

    def __str__(self) -> str:
        return f"Day {self.day()}, {self.now().strftime('%H:%M:%S')}"

if __name__ == "__main__":
    clock = SimClock()
    print(clock)
    while not clock.is_finished():
        clock.advance()
    print(clock, "| ticks:", clock.ticks)
