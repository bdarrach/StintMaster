"""
StintMaster Desktop Bridge
Mirrors the Live Stints Manager page in a terminal UI.
Reads from LMU shared memory and optionally syncs data to Stint Master after the race.

Usage:
  python main.py              # Normal mode (connects to LMU)
  python main.py --mock       # Mock mode (simulated race, no LMU needed)
  python main.py --setup      # Run setup wizard
"""

import sys
import time
import argparse
import threading
import os
from datetime import datetime, timezone

# ── Rich terminal UI ──────────────────────────────────────────────────────────
try:
    from rich.console import Console
    from rich.table import Table
    from rich.live import Live
    from rich.panel import Panel
    from rich.columns import Columns
    from rich.text import Text
    from rich import box
    from rich.prompt import Prompt, Confirm
except ImportError:
    print("ERROR: Missing dependency. Run: pip install -r requirements.txt")
    sys.exit(1)

from lmu_reader import get_reader
from stint_tracker import StintTracker, StintState
from session_recorder import SessionRecorder
from api_client import StintMasterClient, load_config, save_config
from auth import login, load_saved_session, save_session, clear_session

console = Console()

# ── Helpers ───────────────────────────────────────────────────────────────────

def fmt_duration(ms: float) -> str:
    if ms <= 0:
        return "00:00:00"
    total_sec = int(ms / 1000)
    h = total_sec // 3600
    m = (total_sec % 3600) // 60
    s = total_sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def fmt_lap(sec: float) -> str:
    if not sec or sec <= 0:
        return "  —  "
    m = int(sec // 60)
    s = sec % 60
    return f"{m}:{s:06.3f}"


def fmt_pct(val: float) -> str:
    return f"{val * 100:.1f}%"


def fmt_wear(val: float) -> str:
    wear_pct = (1 - val) * 100
    if wear_pct < 15:
        color = "green"
    elif wear_pct < 30:
        color = "yellow"
    elif wear_pct < 50:
        color = "orange3"
    else:
        color = "red"
    return f"[{color}]{wear_pct:.1f}%[/{color}]"


def progress_bar(fraction: float, width: int = 20, color: str = "cyan") -> str:
    filled = int(min(1.0, max(0.0, fraction)) * width)
    bar = "█" * filled + "░" * (width - filled)
    return f"[{color}]{bar}[/{color}]"


# ── Setup wizard ──────────────────────────────────────────────────────────────

def run_setup():
    console.print("\n[bold cyan]StintMaster Desktop Bridge — Setup[/bold cyan]\n")
    cfg = load_config()

    console.print("You'll need your Stint Master API key.")
    console.print("Get it from: [link]https://app.base44.com[/link] → Settings → API Keys\n")

    while True:
        api_key = Prompt.ask("API Key", default=cfg.get("api_key", ""), password=True)
        team_id = Prompt.ask("Team ID (optional — leave blank to auto-detect)", default=cfg.get("team_id", ""))

        cfg["api_key"] = api_key
        cfg["team_id"] = team_id
        save_config(cfg)

        console.print("\n[dim]Testing connection...[/dim]")
        client = StintMasterClient()
        ok, msg = client.test_connection()
        if ok:
            console.print(f"[green]✓ {msg}[/green]")
            console.print("\n[bold green]Setup complete![/bold green]\n")
            break
        else:
            console.print(f"\n[bold red]✗ Connection failed: {msg}[/bold red]")
            console.print("[yellow]Please check your API key and try again.[/yellow]\n")
            retry = Prompt.ask("Try again?", choices=["y", "n"], default="y")
            if retry == "n":
                console.print("\n[dim]Setup cancelled. Window will close in 5 seconds...[/dim]")
                import time; time.sleep(5)
                break


# ── Config picker ─────────────────────────────────────────────────────────────

def pick_config(client: StintMasterClient) -> dict | None:
    console.print("\n[dim]Fetching schedules from Stint Master...[/dim]")
    cfg_data = load_config()
    configs  = client.get_race_configs(cfg_data.get("team_id", ""))

    if not configs:
        console.print("[yellow]No schedules found. Create one on the Stint Master website first.[/yellow]")
        return None

    console.print(f"\n[bold]Available Schedules[/bold] ({len(configs)} found)\n")
    for i, c in enumerate(configs):
        dur   = c.get("race_duration_hours", "?")
        stint = c.get("stint_duration_minutes", "?")
        ndrivers = len(c.get("drivers") or [])
        start = c.get("race_start_utc", "—")[:16].replace("T", " ")
        console.print(f"  [bold cyan]{i+1:>2}[/bold cyan]  {c.get('race_name', 'Unnamed'):<35} "
                      f"[dim]{dur}h · {stint}m stints · {ndrivers} drivers · {start}[/dim]")

    console.print()
    try:
        choice = Prompt.ask("Enter number to load (or 0 to quit)", default="1")
        idx = int(choice) - 1
        if idx < 0:
            return None
        return configs[idx]
    except (ValueError, IndexError):
        return None


# ── Post-race sync ────────────────────────────────────────────────────────────

def post_race_sync(recorder: SessionRecorder, client: StintMasterClient):
    console.print("\n[bold cyan]═══ Post-Race Data Sync ═══[/bold cyan]\n")

    cfg_data = load_config()
    events   = client.get_team_events(cfg_data.get("team_id", ""))

    if not events:
        console.print("[yellow]No events found. Make sure you have a matching event in Stint Master.[/yellow]")
        return

    # Show recent past events
    from datetime import date
    today = date.today().isoformat()
    past  = [e for e in events if e.get("date", "") <= today][:10]

    if not past:
        console.print("[yellow]No past events found to attach data to.[/yellow]")
        return

    console.print("[bold]Select which event to attach this race data to:[/bold]\n")
    for i, ev in enumerate(past):
        has_data = "✓ XML" if ev.get("race_data") else "  —  "
        console.print(f"  [cyan]{i+1:>2}[/cyan]  {ev.get('name','?'):<35} "
                      f"[dim]{ev.get('date','?')}  {has_data}[/dim]")

    console.print()
    try:
        choice = int(Prompt.ask("Enter event number", default="1")) - 1
        if choice < 0 or choice >= len(past):
            console.print("[yellow]Cancelled.[/yellow]")
            return
        event = past[choice]
    except ValueError:
        console.print("[yellow]Cancelled.[/yellow]")
        return

    # Build and push race data
    console.print("\n[dim]Building race data payload...[/dim]")
    race_data = recorder.build_race_data(uploaded_by="desktop_bridge")

    drivers_count = len(race_data.get("drivers", []))
    changes_count = len(race_data.get("driverChanges", []))
    console.print(f"[dim]  {drivers_count} drivers · {changes_count} driver changes · source: live telemetry[/dim]")

    if not Confirm.ask(f"\nSync to [bold]{event.get('name')}[/bold] ({event.get('date')})?"):
        console.print("[yellow]Cancelled.[/yellow]")
        return

    console.print("[dim]Pushing to Stint Master...[/dim]")
    ok, msg = client.push_race_data(event["id"], race_data)
    if ok:
        console.print(f"\n[bold green]✓ {msg}[/bold green]")
        console.print("[dim]Data is now visible in the Detailed View tab on the Analytics page.[/dim]")
    else:
        console.print(f"\n[bold red]✗ {msg}[/bold red]")


# ── Main live display ─────────────────────────────────────────────────────────

def build_display(state: StintState, session, config: dict, now_utc: str, is_mock: bool) -> Panel:
    """Build the full terminal UI layout mirroring the Live page."""

    layout_lines = []

    # ── Header bar ──
    race_name = config.get("race_name", "Unknown Race")
    mode_tag  = " [dim](MOCK)[/dim]" if is_mock else ""
    header = Text()
    header.append("● ", style="red blink")
    header.append(f"Live Stint Manager  ", style="bold white")
    header.append(f"{race_name}", style="bold cyan")
    header.append(mode_tag)
    header.append(f"   UTC {now_utc}", style="dim")
    if state.is_paused:
        header.append("  [PAUSED]", style="bold yellow")

    layout_lines.append(header)
    layout_lines.append("")

    # ── Pre-race countdown ──
    if state.status == "pre-race":
        layout_lines.append(Text(f"  Event starts in  {fmt_duration(state.countdown_ms)}", style="bold cyan"))
        layout_lines.append(Text("  Full schedule shown below.", style="dim"))

    # ── Session active (practice/quali) ──
    elif state.status == "session-active":
        layout_lines.append(Text(f"  Pre-Race Session Active  ·  {fmt_duration(state.race_time_left_ms)} remaining", style="bold cyan"))

    # ── Racing ──
    elif state.status == "racing":
        driver_color = "cyan"
        layout_lines.append(Text("  CURRENT DRIVER", style="dim"))
        layout_lines.append(Text(f"  {state.current_driver}", style=f"bold {driver_color} underline"))
        layout_lines.append("")

        # Stats row
        stint_idx = state.current_stint_idx + 1
        total     = state.total_stints
        time_in   = fmt_duration(state.time_in_stint_ms)
        time_left = fmt_duration(state.time_left_in_stint_ms)
        race_left = fmt_duration(state.race_time_left_ms)

        tl_color = "red" if state.time_left_in_stint_ms < 5 * 60_000 else "white"

        stats = Table.grid(padding=(0, 4))
        stats.add_column(min_width=20)
        stats.add_column(min_width=20)
        stats.add_column(min_width=20)
        stats.add_row(
            Text("STINT\n" + f"#{stint_idx} / {total}", style="dim\nbold white"),
            Text("TIME IN STINT\n" + time_in, style="dim\nbold white"),
            Text("TIME LEFT IN STINT\n" + time_left, style=f"dim\nbold {tl_color}"),
        )
        layout_lines.append(stats)
        layout_lines.append("")

        # Stint progress bar
        fraction = state.time_in_stint_ms / (state.stint_mins * 60_000)
        layout_lines.append(Text("  " + progress_bar(fraction, 40, driver_color)))
        layout_lines.append("")

        # Next driver + race time left
        next_row = Table.grid(padding=(0, 4))
        next_row.add_column(min_width=28)
        next_row.add_column(min_width=28)
        next_label = Text("NEXT DRIVER\n", style="dim")
        next_label.append(state.next_driver or "—", style="bold white")
        next_label.append(f"\n  in {fmt_duration(state.time_left_in_stint_ms)}", style="dim")
        race_label = Text("RACE TIME LEFT\n", style="dim")
        race_label.append(fmt_duration(state.race_time_left_ms), style="bold white")
        next_row.add_row(next_label, race_label)
        layout_lines.append(next_row)
        layout_lines.append("")

        # Extra stint warning
        if state.needs_extra_stint:
            layout_lines.append(Text(
                f"  ⚠  Extra stint required — {fmt_duration(state.extra_time_ms)} of race time remains after planned stints",
                style="bold yellow"
            ))
            layout_lines.append("")

    # ── Extra stint needed ──
    elif state.status == "extra-stint-needed":
        layout_lines.append(Text("  ⚠  ALL PLANNED STINTS COMPLETE", style="bold yellow"))
        layout_lines.append(Text(f"  Race time remaining: {fmt_duration(state.race_time_left_ms)}", style="bold white"))
        layout_lines.append(Text("  Assign a driver manually on the website.", style="dim"))

    # ── Finished ──
    elif state.status == "finished":
        layout_lines.append(Text("  🏁  RACE FINISHED", style="bold white"))
        layout_lines.append(Text("  Press S to sync race data to Stint Master.", style="dim cyan"))

    # ── Live standings table ──
    if session and session.drivers:
        layout_lines.append("")
        layout_lines.append(Text("  LIVE STANDINGS", style="dim"))
        tbl = Table(box=box.SIMPLE, show_header=True, header_style="dim", padding=(0, 1))
        tbl.add_column("P",    width=3,  justify="right")
        tbl.add_column("Driver",        width=22)
        tbl.add_column("Class",         width=5)
        tbl.add_column("Laps",          width=5, justify="right")
        tbl.add_column("Best Lap",      width=9, justify="right")
        tbl.add_column("Last Lap",      width=9, justify="right")
        tbl.add_column("Fuel",          width=6, justify="right")
        tbl.add_column("Tire Wear",     width=10, justify="right")
        tbl.add_column("Pits",          width=5, justify="right")

        for d in session.drivers[:15]:
            avg_wear = (4 - d.tire_wear_fl - d.tire_wear_fr - d.tire_wear_rl - d.tire_wear_rr) / 4
            pit_marker = " [yellow]PIT[/yellow]" if d.in_pits else ""
            name_str   = d.name[:21] + ("…" if len(d.name) > 21 else "")
            tbl.add_row(
                str(d.position) if d.position > 0 else "—",
                name_str + pit_marker,
                d.car_class[:5],
                str(d.laps_completed),
                fmt_lap(d.best_lap_time),
                fmt_lap(d.last_lap_time),
                fmt_pct(d.fuel),
                fmt_wear(1 - avg_wear),
                str(d.pitstops),
            )
        layout_lines.append(tbl)

    # ── Controls footer ──
    layout_lines.append("")
    controls = "[dim]  Controls:  "
    if state.status in ("racing", "session-active", "pre-race"):
        controls += "[bold]P[/bold] Pause/Resume  "
    if state.status == "finished":
        controls += "[bold]S[/bold] Sync to Stint Master  "
    controls += "[bold]Q[/bold] Quit[/dim]"
    layout_lines.append(Text.from_markup(controls))

    # Build panel
    content = "\n".join(str(l) if isinstance(l, str) else l.markup if hasattr(l, "markup") else str(l)
                        for l in layout_lines)

    return Panel(
        content,
        title="[bold red]● [/bold red][bold white]StintMaster Live[/bold white]",
        border_style="zinc" if state.status != "racing" else "cyan",
        padding=(1, 2),
    )


# ── Main entry point ──────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="StintMaster Desktop Bridge")
    parser.add_argument("--mock",  action="store_true", help="Use mock data (no LMU needed)")
    parser.add_argument("--setup", action="store_true", help="Run setup wizard")
    parser.add_argument("--logout", action="store_true", help="Log out and clear saved session")
    args = parser.parse_args()

    if args.setup:
        run_setup()
        return

    if args.logout:
        clear_session()
        console.print("[green]Logged out successfully.[/green]")
        return

    # ── Authentication ────────────────────────────────────────────────────────
    console.print("\n[bold cyan]Stint Master Desktop Bridge[/bold cyan]\n")

    # Check for existing saved session
    session_data = load_saved_session()

    if session_data and session_data.get("user_email"):
        console.print(f"[green]✓ Logged in as [bold]{session_data['user_email']}[/bold][/green]")
        cfg_data = load_config()
    else:
        # No session — open browser login
        console.print("[yellow]Login required. Your browser will open...[/yellow]")
        user_data = login(console)
        if not user_data:
            console.print("[red]Login failed or cancelled.[/red]")
            import time as _t; _t.sleep(3)
            return
        save_session(user_data)
        console.print(f"[green]✓ Logged in as [bold]{user_data['user_email']}[/bold][/green]")
        cfg_data = load_config()

    # Connect to Stint Master
    client = StintMasterClient()
    config = pick_config(client)
    if not config:
        console.print("[yellow]No schedule selected. Exiting.[/yellow]")
        return

    # Connect to LMU
    console.print("\n[dim]Connecting to Le Mans Ultimate...[/dim]")
    reader   = get_reader(mock=args.mock)
    recorder = SessionRecorder()
    tracker  = StintTracker(config)

    console.print(f"[green]✓ Connected ({'mock' if args.mock else 'LMU shared memory'})[/green]")
    console.print(f"[green]✓ Schedule loaded: {config.get('race_name')}[/green]")
    console.print("\n[dim]Starting live display... Press Q to quit.[/dim]\n")
    time.sleep(1)

    # Input handling (non-blocking key detection)
    _quit_event    = threading.Event()
    _sync_event    = threading.Event()

    def key_listener():
        try:
            import keyboard as kb
            while not _quit_event.is_set():
                if kb.is_pressed("q"):
                    _quit_event.set()
                    break
                if kb.is_pressed("p"):
                    tracker.toggle_pause()
                    time.sleep(0.4)  # debounce
                if kb.is_pressed("s"):
                    _sync_event.set()
                    time.sleep(0.4)
                time.sleep(0.05)
        except Exception:
            pass  # keyboard lib may not work in all terminals

    key_thread = threading.Thread(target=key_listener, daemon=True)
    key_thread.start()

    # Main loop
    with Live(console=console, refresh_per_second=2, screen=True) as live:
        while not _quit_event.is_set():
            session = reader.read()
            recorder.tick(session)
            state   = tracker.compute()
            now_utc = datetime.now(timezone.utc).strftime("%H:%M:%S")

            panel = build_display(state, session, config, now_utc, args.mock)
            live.update(panel)

            # Trigger post-race sync
            if _sync_event.is_set() and state.status == "finished":
                _sync_event.clear()
                live.stop()
                post_race_sync(recorder, client)
                input("\nPress Enter to return to live view...")
                live.start()

            time.sleep(0.5)

    reader.disconnect()
    console.print("\n[bold]Session ended.[/bold]")

    # Offer sync on quit if we have data
    if recorder._drivers and state.status in ("finished", "racing"):
        if Confirm.ask("\nSync recorded race data to Stint Master?"):
            post_race_sync(recorder, client)


if __name__ == "__main__":
    main()
