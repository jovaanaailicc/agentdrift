from datetime import datetime, timedelta
from sim import settings

SECONDS_PER_DAY = 60 * 60 * 24
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"   # 2026-12-09 08:06:00, for saved times and times shown without a day number

class SimClock:
    ticks: int
    start_time: datetime

    def __init__(self):
        self.ticks = 0
        self.start_time = datetime.now().replace(hour=settings.SIM_START_HOUR, minute=0, second=0, microsecond=0)

    def advance(self):
        self.ticks += 1

    def seconds(self) -> int:
        return self.ticks * settings.TICK_SECONDS
    
    def day(self) -> int:
        # Calendar day on the village clock: day 1 is the start date, each midnight adds one.
        return (self.now().date() - self.start_time.date()).days + 1

    def now(self) -> datetime:
        return self.start_time + timedelta(seconds=self.seconds())

    def is_night(self) -> bool:
        hour = self.now().hour
        return (hour >= settings.NIGHT_START_HOUR or hour < settings.NIGHT_END_HOUR)

    def is_finished(self) -> bool:
        # Run for SIM_DAYS full 24h periods from the start time, not calendar days.
        return self.seconds() >= settings.SIM_DAYS * SECONDS_PER_DAY

    def __str__(self) -> str:
        return f"Day {self.day()}, {self.now().strftime('%H:%M:%S')}"   # the day number already says the date

if __name__ == "__main__":
    clock = SimClock()
    start = clock.now()
    assert (start.hour, start.minute, start.second, start.microsecond) == (settings.SIM_START_HOUR, 0, 0, 0)
    print(clock)
    while not clock.is_finished():
        clock.advance()
    print(clock, "| ticks:", clock.ticks)
