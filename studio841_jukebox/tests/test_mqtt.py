"""MQTT payloads without a broker. The topic test is the one the broker ACL relies on."""
import json, re, unittest
from pathlib import Path
from jukebox import __version__, mqtt

ALLOWED = re.compile(r"^(studio841/.+|homeassistant/[a-z_]+/studio841_jukebox/.+)$")  # = the ACL


def song(artist, title, path, bpm=None, key=None):
    s = {"artist": artist, "title": title, "path": path}
    if bpm:
        s["bpm"] = str(60 / bpm)
    if key:
        s["key"] = str(key)
    return s


class Mqtt(unittest.TestCase):
    def test_every_topic_is_inside_the_acl(self):
        topics = [t for t, _ in mqtt.discovery("x")] + list(mqtt.payloads({}).keys())
        topics += [mqtt.STATUS, mqtt.AUTOPILOT_SET, mqtt.REQUESTS_SET, mqtt.CLEAR_PRESS]
        for cfg in (json.loads(p) for _, p in mqtt.discovery("x")):
            topics += [v for k, v in cfg.items() if k.endswith("_topic")]
        for t in topics:
            self.assertRegex(t, ALLOWED)
        self.assertNotRegex(mqtt.PROBE, ALLOWED)  # the probe must fall outside, or it tests nothing

    def test_allowed_matches_the_acl(self):
        for t in ("studio841/jukebox/state", "homeassistant/sensor/studio841_jukebox/queue/config",
                  "homeassistant/status"):
            self.assertTrue(mqtt.allowed(t), t)
        for t in ("ring/abc/lock/def/lock/command", "homeassistant/sensor/other/x/config",
                  "homeassistant/status/extra", "studio841", "zzz-acl-probe/studio841_jukebox"):
            self.assertFalse(mqtt.allowed(t), t)

    def test_discovery_names_match_the_planned_entity_ids(self):
        # HA builds the entity id from the device name + entity name: "Studio 841 Jukebox" + "Now playing"
        names = {json.loads(p)["unique_id"]: json.loads(p)["name"] for _, p in mqtt.discovery("0.2.0")}
        self.assertEqual(names["studio841_jukebox_now_playing"], "Now playing")
        self.assertEqual(names["studio841_jukebox_virtualdj"], "VirtualDJ")
        self.assertEqual(names["studio841_jukebox_autopilot"], "Autopilot")
        self.assertEqual(names["studio841_jukebox_requests"], "Requests")
        self.assertEqual(names["studio841_jukebox_ran_out"], "Ran out of songs")
        self.assertEqual(names["studio841_jukebox_clear_skipped"], "Clear skipped songs")
        self.assertEqual(len(names), 9)

    def test_the_device_links_the_request_page(self):
        device = lambda url: json.loads(mqtt.discovery("x", url)[0][1])["device"]
        self.assertEqual(device("http://172.16.0.138:8842/")["configuration_url"], "http://172.16.0.138:8842/")
        self.assertNotIn("configuration_url", device(""))
        self.assertNotIn("configuration_url", device("javascript:alert(1)"))

    def test_a_genre_select_only_with_genres(self):
        self.assertNotIn("studio841_jukebox_genre", [json.loads(p)["unique_id"] for _, p in mqtt.discovery("x")])
        found = {json.loads(p)["unique_id"]: (t, json.loads(p)) for t, p in mqtt.discovery("x", genres=["80s", "Tech house"])}
        topic, cfg = found["studio841_jukebox_genre"]
        self.assertEqual((cfg["options"], cfg["command_topic"]), (["80s", "Tech house"], mqtt.GENRE_SET))
        for t in (topic, cfg["command_topic"]):
            self.assertRegex(t, ALLOWED)
        self.assertEqual(json.loads(mqtt.payloads({"genre": "80s"})[mqtt.STATE])["genre"], "80s")

    def test_the_button_has_no_state(self):
        cfg = {json.loads(p)["unique_id"]: json.loads(p) for _, p in mqtt.discovery("x")}["studio841_jukebox_clear_skipped"]
        self.assertNotIn("state_topic", cfg)
        self.assertEqual((cfg["command_topic"], cfg["payload_press"]), (mqtt.CLEAR_PRESS, "PRESS"))

    def test_ran_out_is_a_problem_sensor_with_the_reason(self):
        cfg = {json.loads(p)["unique_id"]: json.loads(p) for _, p in mqtt.discovery("x")}["studio841_jukebox_ran_out"]
        self.assertEqual(cfg["device_class"], "problem")
        self.assertEqual(cfg["json_attributes_topic"], mqtt.STATE)
        state = json.loads(mqtt.payloads({"connected": True, "ran_out": "repeating", "catalogue": 8})[mqtt.STATE])
        self.assertEqual((state["ran_out"], state["catalogue"]), ("repeating", 8))
        self.assertIsNone(json.loads(mqtt.payloads({"connected": True})[mqtt.STATE])["ran_out"])

    def test_payloads_take_now_playing_from_the_top_of_automix(self):
        top = song("Cameo", "Candy", "netsearch://ap1", bpm=112, key=17)
        status = {"connected": True, "automix_on": True, "autopilot": True, "automix_count": 7,
                  "automix": [top, song("Madonna", "Holiday", "netsearch://ap2")],
                  "decks": {"1": {"loaded": True, "audible": True, "path": "netsearch://ap1", "pos": 0.29, "bpm": 112.4}}}
        p = mqtt.payloads(status)
        state = json.loads(p[mqtt.STATE])
        self.assertEqual(state, {"connected": True, "automix_on": True, "autopilot": True, "requests": False,
                                 "ran_out": None, "catalogue": 0, "genre": "",
                                 "now_playing": "Cameo - Candy", "up_next": "Madonna - Holiday", "queue": 6})
        now = json.loads(p[mqtt.NOW])
        self.assertEqual((now["bpm"], now["key"], now["position"]), (112.0, "C#", 0.29))
        self.assertEqual(json.loads(p[mqtt.QUEUE]), {"songs": ["Madonna - Holiday"], "picked_by": [None], "skipped": 0})

    def test_queue_names_who_picked_each_song(self):
        status = {"connected": True, "automix_on": True, "picked_by": {"p2": "Ann"},
                  "automix": [song("a", "b", "p1"), song("Madonna", "Holiday", "p2"), song("c", "d", "p3")]}
        self.assertEqual(json.loads(mqtt.payloads(status)[mqtt.QUEUE])["picked_by"], ["Ann", None])

    def test_disconnected_clears_now_playing(self):
        state = json.loads(mqtt.payloads({"connected": False, "automix": [song("a", "b", "p")]})[mqtt.STATE])
        self.assertEqual((state["connected"], state["now_playing"], state["queue"]), (False, "", 0))

    def test_switch_command(self):
        self.assertIs(mqtt.switch_command(b"ON"), True)
        self.assertIs(mqtt.switch_command(b"off"), False)
        self.assertIsNone(mqtt.switch_command(b"maybe"))

    def test_version_matches_config(self):
        config = (Path(__file__).parent.parent / "config.yaml").read_text()
        self.assertIn(f'version: "{__version__}"', config)


if __name__ == "__main__":
    unittest.main()
