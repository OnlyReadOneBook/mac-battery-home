import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class TickContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.base = self.home / '.config/battery-home'
        self.base.mkdir(parents=True)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.commands = self.home / 'commands'
        self.commands.write_text('')
        self.write_executable('open', 'echo "open $*" >> "$HOME/commands"')
        self.write_executable('smc', 'echo "smc $*" >> "$HOME/commands"')
        self.write_executable('sleep', ':')
        self.write_executable('osascript', 'echo "osascript $*" >> "$HOME/commands"')
        self.write_executable('caffeinate', ':')
        self.write_executable('ipconfig', 'cat "$HOME/gateway"')
        self.write_executable('pmset', 'echo " -InternalBattery-0 80%; AC attached; not charging"')
        self.write_executable('defaults', 'cat "$HOME/aldente-limit"')
        self.home.joinpath('aldente-limit').write_text('50')
        self.base.joinpath('config').write_text(f'HOME_GATEWAY="home"\nSUDO_CLI=""\nSMC_CLI="{self.bin / "smc"}"\nCAFFEINATE_CLI="{self.bin / "caffeinate"}"\nDEFAULTS_CLI="{self.bin / "defaults"}"\n')
        self.base.joinpath('calendar-url').write_text('synthetic')
        self.base.joinpath('venv/bin').mkdir(parents=True)
        p = self.base / 'venv/bin/python'
        p.write_text('#!/bin/zsh\ncat "$HOME/mode"\n'); p.chmod(0o755)
        self.home.joinpath('gateway').write_text('home')
        self.home.joinpath('mode').write_text('home')

    def write_executable(self, name, code):
        p = self.bin / name
        p.write_text('#!/bin/zsh\n' + code + '\n'); p.chmod(0o755)

    def tick(self, previous, mode='home', gateway='home'):
        self.home.joinpath('.battery-home-state').write_text(previous)
        self.home.joinpath('mode').write_text(mode)
        self.home.joinpath('gateway').write_text(gateway)
        self.commands.write_text('')
        r = subprocess.run(['/bin/zsh', str(Path(__file__).with_name('battery-home.sh'))],
                           env={**os.environ, 'HOME': str(self.home), 'PATH': str(self.bin) + ':/usr/bin:/bin:/usr/sbin:/sbin'},
                           text=True, capture_output=True)
        return r, self.commands.read_text(), self.home.joinpath('.battery-home-state').read_text().strip()

    def test_charging_window_interrupts_home_discharge(self):
        r, log, state = self.tick('home-discharge', 'prepare')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('CHIE -w 00', log)
        self.assertIn('aldente://limit/100', log)
        self.assertEqual(state, 'prepare')

    def test_end_of_charge_window_drains_to_home_limit(self):
        r, log, state = self.tick('prepare', 'home')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('aldente://limit/50', log)
        self.assertIn('CHIE -w 08', log)
        self.assertLess(log.index('aldente://limit/50'), log.index('to quit'))
        self.assertLess(log.index('to quit'), log.index('CHIE -w 08'))
        self.assertEqual(state, 'home-discharge')

    def test_return_home_cuts_adapter(self):
        r, log, state = self.tick('away', 'home')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('CHIE -w 08', log)
        self.assertEqual(state, 'home-discharge')

    def test_discharge_continues_until_limit(self):
        self.write_executable('smc', 'echo "smc $*" >> "$HOME/commands"; echo "  CHIE  [hex_]  (bytes 08)"')
        r, log, state = self.tick('home-discharge', 'home')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('CHIE -w', log)
        self.assertEqual(state, 'home-discharge')

    def test_discharge_cuts_adapter_again_when_it_came_back(self):
        self.write_executable('smc', 'echo "smc $*" >> "$HOME/commands"; echo "  CHIE  [hex_]  (bytes 00)"')
        r, log, state = self.tick('home-discharge', 'home')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('CHIE -w 08', log)
        self.assertIn('to quit', log)
        self.assertIn('cut again', r.stdout)
        self.assertEqual(state, 'home-discharge')

    def test_manual_limit_during_discharge_stops_drain(self):
        self.base.joinpath('set-limit').write_text('50')
        self.home.joinpath('aldente-limit').write_text('100')
        r, log, state = self.tick('home-discharge', 'home')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('CHIE -w 00', log)
        self.assertNotIn('CHIE -w 08', log)
        self.assertNotIn('to quit', log)
        self.assertEqual(state, 'home')
        _, log, state = self.tick('home', 'home')
        self.assertNotIn('CHIE -w', log)
        self.assertEqual(state, 'home')

    def test_discharge_ends_at_limit(self):
        self.write_executable('pmset', 'echo " -InternalBattery-0 50%; discharging"')
        _, log, state = self.tick('home-discharge', 'home')
        self.assertIn('CHIE -w 00', log)
        self.assertLess(log.index('open -g -b com.apphousekitchen.aldente-pro'), log.index('CHIE -w 00'))
        self.assertEqual(state, 'home')

    def test_lost_gateway_or_expired_calendar_restores_power(self):
        for mode, gateway in [('home', ''), ('unknown', 'home')]:
            with self.subTest(mode=mode, gateway=gateway):
                _, log, state = self.tick('home-discharge', mode, gateway)
                self.assertIn('CHIE -w 00', log)
                self.assertEqual(state, 'home')

    def set_limits(self, written, current):
        self.base.joinpath('set-limit').write_text(written)
        self.home.joinpath('aldente-limit').write_text(current)

    def test_manual_limit_is_not_raised(self):
        self.set_limits('100', '50')
        for previous, mode in [('prepare', 'away'), ('home', 'prepare'), ('home-discharge', 'prepare')]:
            with self.subTest(previous=previous, mode=mode):
                r, log, state = self.tick(previous, mode)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn('aldente://limit', log)
                self.assertEqual(state, mode)
                self.assertIn('manual limit kept', r.stdout)
        self.assertEqual(self.base.joinpath('set-limit').read_text().strip(), '100')

    def test_manual_hold_still_restores_adapter(self):
        self.set_limits('100', '50')
        _, log, _ = self.tick('home-discharge', 'away')
        self.assertIn('CHIE -w 00', log)

    def test_limit_written_by_script_is_raised(self):
        for written, current in [('100', '100'), ('50', '50'), ('', '50')]:
            with self.subTest(written=written, current=current):
                self.set_limits(written, current)
                _, log, state = self.tick('home', 'prepare')
                self.assertIn('aldente://limit/100', log)
                self.assertEqual(state, 'prepare')
                self.assertEqual(self.base.joinpath('set-limit').read_text().strip(), '100')

    def test_manual_discharge_is_not_charged(self):
        self.write_executable('pmset', 'echo " -InternalBattery-0 80%; AC attached; discharging"')
        for previous, mode in [('home', 'prepare'), ('prepare', 'away'), ('home', 'away')]:
            with self.subTest(previous=previous, mode=mode):
                r, log, state = self.tick(previous, mode)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn('aldente://limit', log)
                self.assertNotIn('CHIE -w', log)
                self.assertEqual(state, mode)
                self.assertIn('manual discharge kept', r.stdout)

    def test_scripted_discharge_yields_to_charge_window(self):
        self.write_executable('pmset', 'echo " -InternalBattery-0 80%; AC attached; discharging"')
        self.write_executable('smc', 'echo "smc $*" >> "$HOME/commands"; if [[ "$*" == *-r* ]]; then echo "  CHIE  [hex_]  (bytes 08)"; fi')
        _, log, state = self.tick('home-discharge', 'prepare')
        self.assertIn('CHIE -w 00', log)
        self.assertIn('aldente://limit/100', log)
        self.assertEqual(state, 'prepare')

    def test_battery_only_discharge_is_not_a_hold(self):
        self.write_executable('pmset', 'echo " -InternalBattery-0 80%; discharging"')
        _, log, state = self.tick('home', 'away')
        self.assertIn('aldente://limit/100', log)

    def test_returning_home_ends_manual_hold(self):
        self.set_limits('100', '50')
        _, log, _ = self.tick('away', 'home')
        self.assertIn('aldente://limit/50', log)
        self.assertEqual(self.base.joinpath('set-limit').read_text().strip(), '50')

    def test_full_battery_in_charge_window_drains_to_home_limit(self):
        self.write_executable('pmset', 'echo " -InternalBattery-0 100%; AC attached; charged"')
        self.set_limits('100', '100')
        r, log, state = self.tick('prepare', 'prepare')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('aldente://limit/50', log)
        self.assertIn('CHIE -w 08', log)
        self.assertEqual(state, 'home-discharge')
        self.assertEqual(self.base.joinpath('set-limit').read_text().strip(), '50')
        self.home.joinpath('aldente-limit').write_text('50')
        self.write_executable('smc', 'echo "smc $*" >> "$HOME/commands"; echo "  CHIE  [hex_]  (bytes 08)"')
        _, log, state = self.tick('home-discharge', 'prepare')
        self.assertNotIn('CHIE -w', log)
        self.assertNotIn('aldente://', log)
        self.assertEqual(state, 'home-discharge')
        _, log, state = self.tick('home-discharge', 'away')
        self.assertIn('CHIE -w 00', log)
        self.assertIn('aldente://limit/100', log)

    def test_partial_battery_in_charge_window_keeps_away_limit(self):
        self.set_limits('100', '100')
        _, log, state = self.tick('prepare', 'prepare')
        self.assertEqual(log, '')
        self.assertEqual(state, 'prepare')

    def test_charged_while_off_at_home_drains_again(self):
        self.write_executable('pmset', 'echo "Now drawing from \'AC Power\'"; echo " -InternalBattery-0 100%; charged"')
        r, log, state = self.tick('home', 'home')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('aldente://limit/50', log)
        self.assertIn('CHIE -w 08', log)
        self.assertEqual(state, 'home-discharge')

    def test_near_home_limit_at_home_is_left_alone(self):
        self.write_executable('pmset', 'echo "Now drawing from \'AC Power\'"; echo " -InternalBattery-0 55%; charged"')
        _, log, state = self.tick('home', 'home')
        self.assertEqual(log, '')
        self.assertEqual(state, 'home')

    def test_manual_limit_at_home_is_not_drained(self):
        self.write_executable('pmset', 'echo "Now drawing from \'AC Power\'"; echo " -InternalBattery-0 100%; charged"')
        self.set_limits('100', '50')
        _, log, state = self.tick('home', 'home')
        self.assertNotIn('CHIE -w 08', log)
        self.assertEqual(state, 'home')

    def test_failed_limit_change_retries_next_tick(self):
        self.write_executable('open', 'exit 1')
        r, _, state = self.tick('home', 'prepare')
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(state, 'home')


if __name__ == '__main__':
    unittest.main()
