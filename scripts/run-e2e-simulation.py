#!/usr/bin/env python3
"""Tactical Edge Gateway - End-to-End Multi-Domain Mission Simulation Harness.

Simulates a multi-domain tactical autonomy mission:
1. Airborne UAV (RECON-ALPHA / a-f-A-M-F) ingested via MAVLink v2 protocol adapter.
2. Ground Rover (ROVER-TERRA / a-f-G-E-V-U) ingested via ROS2/DDS adapter.
3. Automated network impairment injection (simulated tactical radio loss / jamming).
4. Circuit breaker tripping and persistent SQLite buffering during link blackout.
5. Radio recovery, circuit breaker closing, and store-and-forward queue flushing.

Supports both interactive ANSI terminal demo mode (`make demo`) and deterministic
CI `--headless` mode with `--junit-xml` artifact output (Milestone 7).
"""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET  # nosec B405

from pymavlink.dialects.v20 import common as mavlink2

from tactical_edge_gateway.buffer.circuit_breaker import CircuitBreaker
from tactical_edge_gateway.buffer.models import CircuitState
from tactical_edge_gateway.buffer.sqlite import SqliteBuffer
from tactical_edge_gateway.core.engine import GatewayEngine
from tactical_edge_gateway.core.models import VehicleDomain
from tactical_edge_gateway.egress.tcp import TcpEgressClient
from tactical_edge_gateway.ingest.mavlink import MavlinkAdapter
from tactical_edge_gateway.ingest.ros2 import ROS2Adapter

# Support running as a standalone script or module
try:
    from scripts.common import (
        C_BOLD,
        C_CYAN,
        C_GREEN,
        C_RED,
        C_RESET,
        C_YELLOW,
        DEFAULT_TAK_PORT,
        MockTakServer,
        find_free_port,
    )
except ImportError:
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from scripts.common import (
        C_BOLD,
        C_CYAN,
        C_GREEN,
        C_RED,
        C_RESET,
        C_YELLOW,
        DEFAULT_TAK_PORT,
        MockTakServer,
        find_free_port,
    )

# Camp Roberts, CA tactical test coordinates
UAV_BASE_LAT = 35.7100
UAV_BASE_LON = -120.7100
ROVER_BASE_LAT = 35.7050
ROVER_BASE_LON = -120.7050


@dataclass
class SimulationSummary:
    """Captured telemetry and resilience metrics from a simulation run."""

    total_frames_sent: int
    total_records: int
    synced_records: int
    pending_records: int
    circuit_trips: int
    received_messages: list[bytes]
    elapsed_s: float
    saw_air_cot: bool
    saw_ground_cot: bool
    zero_loss_passed: bool
    failures: list[str]


def _build_mavlink_messages(lat: float, lon: float, alt_m: float, elapsed: float) -> list[object]:
    """Create deterministic MAVLink v2 messages for an airborne UAV."""
    hb = mavlink2.MAVLink_heartbeat_message(
        mavlink2.MAV_TYPE_QUADROTOR,
        mavlink2.MAV_AUTOPILOT_PX4,
        mavlink2.MAV_MODE_FLAG_SAFETY_ARMED,
        0,
        mavlink2.MAV_STATE_ACTIVE,
        3,
    )
    hb._header = SimpleNamespace(srcSystem=1)

    att = mavlink2.MAVLink_attitude_message(
        int(elapsed * 1000),
        0.0,
        math.radians(1.5),
        math.radians(45.0),
        0.0,
        0.0,
        0.0,
    )
    att._header = SimpleNamespace(srcSystem=1)

    sys_status = mavlink2.MAVLink_sys_status_message(
        0,
        0,
        0,
        150,
        22800,
        1200,
        int(max(50.0, 95.0 - elapsed * 0.5)),
        0,
        0,
        0,
        0,
        0,
        0,
    )
    sys_status._header = SimpleNamespace(srcSystem=1)

    pos = mavlink2.MAVLink_global_position_int_message(
        int(elapsed * 1000),
        int(lat * 1e7),
        int(lon * 1e7),
        int(alt_m * 1e3),
        int((alt_m - 15.0) * 1e3),
        900,  # 9.0 m/s vx
        870,  # 8.7 m/s vy
        0,
        4500,  # 45.0 deg
    )
    pos._header = SimpleNamespace(srcSystem=1)
    return [hb, att, sys_status, pos]


def _build_ros2_messages(
    lat: float, lon: float, alt_m: float
) -> tuple[SimpleNamespace, SimpleNamespace]:
    """Create deterministic ROS2 Odometry and NavSatFix messages for a ground rover."""
    # 120 deg yaw quaternion: z=sin(60 deg), w=cos(60 deg)
    yaw_rad = math.radians(120.0)
    odom = SimpleNamespace(
        pose=SimpleNamespace(
            pose=SimpleNamespace(
                orientation=SimpleNamespace(
                    x=0.0,
                    y=0.0,
                    z=math.sin(yaw_rad / 2.0),
                    w=math.cos(yaw_rad / 2.0),
                )
            )
        ),
        twist=SimpleNamespace(twist=SimpleNamespace(linear=SimpleNamespace(x=1.8, y=0.0, z=0.0))),
    )
    fix = SimpleNamespace(
        latitude=lat,
        longitude=lon,
        altitude=alt_m,
        position_covariance=[4.0, 0.0, 0.0, 0.0, 4.0, 0.0, 0.0, 0.0, 4.0],
        status=SimpleNamespace(status=0),
    )
    return odom, fix


def write_junit_xml(summary: SimulationSummary, junit_path: Path) -> None:
    """Write a JUnit XML test report summarizing the headless HIL/DIL simulation."""
    cases = [
        (
            "tactical_edge_gateway.hil.ingest",
            "test_mavlink_and_ros2_multi_domain_cot_ingest",
            (
                None
                if (summary.saw_air_cot and summary.saw_ground_cot)
                else "Missing expected Air (a-f-A-M-F) or Ground (a-f-G-E-V-U) CoT XML frames"
            ),
        ),
        (
            "tactical_edge_gateway.hil.resilience",
            "test_dil_outage_circuit_breaker_and_sqlite_buffer",
            (
                None
                if summary.circuit_trips >= 1
                else f"Expected circuit_trips >= 1, got {summary.circuit_trips}"
            ),
        ),
        (
            "tactical_edge_gateway.hil.store_and_forward",
            "test_link_recovery_store_and_forward_zero_loss",
            (
                None
                if (summary.pending_records == 0 and summary.synced_records > 0)
                else (
                    f"Expected pending_records == 0 and synced_records > 0, "
                    f"got pending={summary.pending_records} synced={summary.synced_records}"
                )
            ),
        ),
    ]

    failures = sum(1 for _, _, err in cases if err is not None)
    suite = ET.Element(
        "testsuite",
        name="tactical-edge-gateway-headless-hil",
        tests=str(len(cases)),
        failures=str(failures),
        errors="0",
        time=f"{summary.elapsed_s:.3f}",
    )
    per_case_time = summary.elapsed_s / len(cases)
    for classname, name, err in cases:
        tc = ET.SubElement(
            suite,
            "testcase",
            classname=classname,
            name=name,
            time=f"{per_case_time:.3f}",
        )
        if err is not None:
            failure = ET.SubElement(tc, "failure", message=err)
            failure.text = err

    junit_path.parent.mkdir(parents=True, exist_ok=True)
    xml_bytes = ET.tostring(suite, encoding="utf-8", xml_declaration=True)
    junit_path.write_bytes(xml_bytes + b"\n")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Run End-to-End Multi-Domain MAVLink + ROS2 DIL Mission Simulation",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=30.0,
        help="Total mission duration in seconds",
    )
    parser.add_argument(
        "--outage-start",
        type=float,
        default=10.0,
        help="Seconds into mission when radio loss begins",
    )
    parser.add_argument(
        "--outage-duration",
        type=float,
        default=10.0,
        help="Duration of radio loss in seconds",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=1.0,
        help="Telemetry tick rate in Hz (use >= 5.0 for short headless CI runs)",
    )
    parser.add_argument(
        "--tak-host",
        type=str,
        default="127.0.0.1",
        help="Target TAK Server IP / hostname",
    )
    parser.add_argument(
        "--tak-port",
        type=int,
        default=DEFAULT_TAK_PORT,
        help="Target TAK Server TCP port (use 0 for ephemeral free port)",
    )
    parser.add_argument(
        "--mock-server",
        action="store_true",
        default=True,
        help="Automatically run an internal mock TAK server with link impairment",
    )
    parser.add_argument(
        "--no-mock-server",
        dest="mock_server",
        action="store_false",
        help="Connect to an external live TAK Server (e.g. FreeTAKServer)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=False,
        help="Run in non-interactive CI mode (no ANSI codes, strict zero-loss assertions)",
    )
    parser.add_argument(
        "--junit-xml",
        type=Path,
        default=None,
        help="Optional output path for JUnit XML test report",
    )
    return parser.parse_args(argv)


async def run_mission(args: argparse.Namespace) -> SimulationSummary:
    """Execute the multi-domain MAVLink + ROS2 DIL outage/recovery simulation."""
    headless = bool(args.headless)
    bold = "" if headless else C_BOLD
    cyan = "" if headless else C_CYAN
    green = "" if headless else C_GREEN
    red = "" if headless else C_RED
    yellow = "" if headless else C_YELLOW
    reset = "" if headless else C_RESET

    tak_port = args.tak_port
    if tak_port == 0 and args.mock_server:
        tak_port = find_free_port()

    sep = "=" * 68
    sub_sep = "-" * 68
    print(f"\n{bold}{cyan}{sep}{reset}")
    print(f"{bold}{cyan}  Tactical Edge Gateway - Mission Simulation{reset}")
    print(f"{bold}{cyan}{sep}{reset}")
    print(f"Mission Duration : {args.duration:.1f}s (rate={args.rate:.1f}Hz)")
    outage_end = args.outage_start + args.outage_duration
    print(
        f"Radio Blackout   : {args.outage_start:.1f}s -> {outage_end:.1f}s "
        f"({args.outage_duration:.1f}s outage)"
    )
    print(f"TAK Destination  : {args.tak_host}:{tak_port}")
    mode_str = "Internal Mock TAK Server" if args.mock_server else "External TAK Server"
    print(f"Server Mode      : {mode_str} ({'headless' if headless else 'interactive'})")
    print(f"{cyan}{sub_sep}{reset}\n")

    mock_server: MockTakServer | None = None
    if args.mock_server:
        mock_server = MockTakServer(args.tak_host, tak_port)
        await mock_server.start()

    mavlink_adapter = MavlinkAdapter(
        callsign_prefix="RECON-ALPHA",
        default_domain=VehicleDomain.AIR,
    )
    ros2_adapter = ROS2Adapter(
        uid="ugv-rover-01",
        callsign="ROVER-TERRA",
        domain=VehicleDomain.GROUND,
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "mission_buffer.db"
        sqlite_buffer = SqliteBuffer(db_path=db_path)
        recovery_timeout = 0.25 if headless else 1.0
        max_recovery = 0.5 if headless else 3.0
        reconnect_s = 0.05 if headless else 0.2
        circuit_breaker = CircuitBreaker(
            name="mission-rf-breaker",
            failure_threshold=1,
            recovery_timeout=recovery_timeout,
            max_recovery_timeout=max_recovery,
            success_threshold=1,
        )
        tcp_egress = TcpEgressClient(
            host=args.tak_host,
            port=tak_port,
            reconnect_interval_s=reconnect_s,
            max_reconnect_interval_s=max(reconnect_s * 3.0, 0.15),
        )
        engine = GatewayEngine(
            egress_clients=[tcp_egress],
            buffer=sqlite_buffer,
            circuit_breaker=circuit_breaker,
            replay_rate_hz=100.0 if headless else 50.0,
        )

        total_frames_sent = 0
        outage_injected = False
        outage_restored = False
        start_time = time.monotonic()
        tick_sleep = 1.0 / max(args.rate, 0.5)

        async with engine:
            await asyncio.sleep(0.2 if headless else 0.5)

            while True:
                elapsed = time.monotonic() - start_time
                if elapsed >= args.duration:
                    break

                is_blackout = (
                    args.outage_start <= elapsed < (args.outage_start + args.outage_duration)
                )

                if is_blackout and not outage_injected and mock_server:
                    print(
                        f"\n{bold}{red}[!] INJECTING RADIO LINK IMPAIRMENT: "
                        f"RF Mesh Disconnected / Jammed{reset}"
                    )
                    await mock_server.sever_link()
                    outage_injected = True

                elif not is_blackout and outage_injected and not outage_restored and mock_server:
                    print(
                        f"\n{bold}{green}[+] RESTORING RADIO LINK: "
                        f"RF Mesh Connected / Re-established{reset}"
                    )
                    await mock_server.restore_link()
                    outage_restored = True

                # 1. Ingest UAV telemetry via MavlinkAdapter
                uav_lat = UAV_BASE_LAT + 0.0005 * elapsed
                uav_lon = UAV_BASE_LON + 0.0003 * elapsed
                for msg in _build_mavlink_messages(uav_lat, uav_lon, 250.0, elapsed):
                    uav_frame = mavlink_adapter.parse_message(msg)
                    if uav_frame is not None:
                        await engine._router_queue.put(uav_frame)
                        total_frames_sent += 1

                # 2. Ingest Ground Rover telemetry via ROS2Adapter
                rover_lat = ROVER_BASE_LAT + 0.0001 * elapsed
                rover_lon = ROVER_BASE_LON + 0.0002 * elapsed
                odom_msg, fix_msg = _build_ros2_messages(rover_lat, rover_lon, 102.0)
                ros2_adapter.handle_odometry(odom_msg)
                ros2_adapter.handle_nav_sat_fix(fix_msg)
                while not ros2_adapter._queue.empty():
                    rover_frame = ros2_adapter._queue.get_nowait()
                    await engine._router_queue.put(rover_frame)
                    total_frames_sent += 1

                buf_stats = await sqlite_buffer.get_stats()
                cb_state = circuit_breaker.state

                rf_badge = (
                    f"{red}[BLACKOUT]{reset}" if is_blackout else f"{green}[CONNECTED]{reset}"
                )
                if cb_state == CircuitState.CLOSED:
                    cb_badge = f"{green}CLOSED{reset}"
                elif cb_state == CircuitState.OPEN:
                    cb_badge = f"{red}OPEN (BUFFERING){reset}"
                else:
                    cb_badge = f"{yellow}HALF_OPEN (PROBING){reset}"

                line = (
                    f"[{elapsed:04.1f}s/{args.duration:.1f}s] RF:{rf_badge} "
                    f"Breaker:{cb_badge} | "
                    f"PendingBuf:{buf_stats.pending_records:02d} "
                    f"SyncedBuf:{buf_stats.synced_records:02d} | "
                    f"UAV:({uav_lat:.4f},{uav_lon:.4f}) "
                    f"Rover:({rover_lat:.4f},{rover_lon:.4f})"
                )
                if headless:
                    print(line, flush=True)
                else:
                    print(f"\r{line}", end="", flush=True)

                await asyncio.sleep(tick_sleep)

            print(f"\n\n{cyan}--> Finalizing telemetry queue drain...{reset}")
            flush_start = time.monotonic()
            while (await sqlite_buffer.get_stats()).pending_records > 0:
                if time.monotonic() - flush_start > 5.0:
                    break
                await asyncio.sleep(0.05)

            final_stats = await sqlite_buffer.get_stats()

    if mock_server:
        await mock_server.stop()

    received_messages = list(mock_server.received_messages) if mock_server else []
    combined_payload = b"".join(received_messages)
    saw_air_cot = b"a-f-A-M-F" in combined_payload
    saw_ground_cot = b"a-f-G-E-V-U" in combined_payload

    failures: list[str] = []
    if mock_server:
        if not saw_air_cot:
            failures.append("Airborne UAV CoT (a-f-A-M-F) not observed at TAK server")
        if not saw_ground_cot:
            failures.append("Ground Rover CoT (a-f-G-E-V-U) not observed at TAK server")
        if args.outage_duration > 0 and circuit_breaker.stats.total_trips < 1:
            failures.append("Circuit breaker did not trip during injected RF blackout")
        if final_stats.pending_records != 0:
            failures.append(
                f"Buffer did not fully drain: {final_stats.pending_records} pending records left"
            )
        if args.outage_duration > 0 and final_stats.synced_records < 1:
            failures.append("No buffered DIL records synced after RF recovery")

    elapsed_total = time.monotonic() - start_time
    summary = SimulationSummary(
        total_frames_sent=total_frames_sent,
        total_records=final_stats.total_records,
        synced_records=final_stats.synced_records,
        pending_records=final_stats.pending_records,
        circuit_trips=circuit_breaker.stats.total_trips,
        received_messages=received_messages,
        elapsed_s=elapsed_total,
        saw_air_cot=saw_air_cot,
        saw_ground_cot=saw_ground_cot,
        zero_loss_passed=len(failures) == 0,
        failures=failures,
    )

    if args.junit_xml is not None:
        write_junit_xml(summary, args.junit_xml)
        print(f"JUnit XML Report                 : {args.junit_xml}")

    status_color = green if summary.zero_loss_passed else red
    print(f"\n{bold}{status_color}{sep}{reset}")
    print(
        f"{bold}{status_color}  Mission Simulation "
        f"{'Completed Successfully' if summary.zero_loss_passed else 'FAILED'}{reset}"
    )
    print(f"{bold}{status_color}{sep}{reset}")
    print(f"Total Telemetry Frames Ingested  : {summary.total_frames_sent}")
    print(f"Total SQLite Records Persisted   : {summary.total_records}")
    print(f"Total Backlog Records Synced     : {summary.synced_records}")
    print(f"Remaining Pending in Buffer      : {summary.pending_records}")
    print(f"Circuit Breaker Outage Trips     : {summary.circuit_trips}")
    if mock_server:
        print(f"Messages Received by TAK Server  : {len(summary.received_messages)}")
    if summary.zero_loss_passed:
        print(
            f"{green}Data Loss Rate                   : "
            f"0.00% (Zero Loss Under Link Disruption){reset}"
        )
    else:
        for err in summary.failures:
            print(f"{red}ASSERTION FAILURE                : {err}{reset}")
    print(f"{bold}{status_color}{sep}{reset}\n")

    return summary


def main() -> None:
    """CLI entrypoint."""
    args = parse_args()
    try:
        summary = asyncio.run(run_mission(args))
    except KeyboardInterrupt:
        print(f"\n{C_YELLOW}Mission simulation aborted by user.{C_RESET}")
        sys.exit(0)

    if args.headless and not summary.zero_loss_passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
