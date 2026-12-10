from collections.abc import Iterator
from decimal import Decimal
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

PathArgument = Annotated[str, Field(min_length=1, max_length=4096)]
Frequency = Annotated[FiniteFloat, Field(gt=0)]
FrequencyPoints = Annotated[list[Frequency], Field(max_length=25)]
ParameterName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=64)]
ParameterValues = Annotated[dict[ParameterName, FiniteFloat], Field(max_length=64)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sweep(Input):
    start_hz: Frequency
    stop_hz: Frequency
    step_hz: Frequency

    @property
    def intervals(self) -> int:
        start, stop, step = map(Decimal, map(str, (self.start_hz, self.stop_hz, self.step_hz)))
        return round((stop - start) / step)

    @model_validator(mode="after")
    def validate_grid(self) -> Self:
        if self.stop_hz < self.start_hz:
            raise ValueError("stop_hz must be at or above start_hz")
        start, stop, step = map(Decimal, map(str, (self.start_hz, self.stop_hz, self.step_hz)))
        count = (stop - start) / step
        if count > 100_000 or abs(count - round(count)) > Decimal("1e-8"):
            raise ValueError("Sweep must contain at most 100001 regularly spaced points")
        return self

    def segments(self, points_per_segment: int) -> Iterator["Sweep"]:
        start, step = map(Decimal, map(str, (self.start_hz, self.step_hz)))
        for index in range(0, self.intervals + 1, points_per_segment):
            last = min(self.intervals, index + points_per_segment - 1)
            yield Sweep(
                start_hz=float(start + index * step),
                stop_hz=float(start + last * step),
                step_hz=self.step_hz,
            )


class MomSweep(Input):
    start_hz: Frequency
    stop_hz: Frequency
    points: Annotated[int, Field(ge=1, le=100_001)]
    method: Literal["linear"] = "linear"

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.stop_hz < self.start_hz or (self.start_hz == self.stop_hz) != (self.points == 1):
            raise ValueError("Use ascending endpoints or identical endpoints for a single point")
        return self


class FemOverrides(Input):
    cores: Annotated[int, Field(ge=1)] = 1
    sweep: Sweep | None = None
    eigen_modes: Annotated[int, Field(ge=1, le=100)] | None = None
    eigen_min_hz: Frequency | None = None
    max_passes: Annotated[int, Field(ge=1, le=100)] | None = None


class Cavity(Input):
    a_m: Frequency
    b_m: Frequency
    length_m: Frequency
    relative_permittivity: Frequency = 1.0
    relative_permeability: Frequency = 1.0
    max_index: Annotated[int, Field(ge=1, le=30)] = 10


class JobAccepted(BaseModel):
    job_id: str
    state: Literal["queued"] = "queued"
    run_dir: str


class JobSummary(BaseModel):
    job_id: str
    kind: str
    state: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    elapsed_seconds: float
    run_dir: str
    metadata_path: str
    exit_code: int | None = None
    error: str | None = None
    progress: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[str] = Field(default_factory=list)
    artifact_count: int = 0
    result: dict[str, Any] = Field(default_factory=dict)
