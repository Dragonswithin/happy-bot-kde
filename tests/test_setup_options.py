"""Starting with no model service, on machines unlike the development desktop."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch
from happy_bot.setup_options import describe, GIB, options, gpu_plan, kfd_node, model_downloaded


class SetupOptionsTests(unittest.TestCase):
    def options(self, os_id="", like="", ram=None, threads=4, arch="x86_64"):
        memory = {"MemTotal": 64 * GIB}
        if ram is not None:
            memory["MemAvailable"] = int(ram * GIB)
        return describe({"ID": os_id, "ID_LIKE": like}, arch, threads, memory, False, False)

    def test_download_requires_the_complete_model_in_the_active_store(self):
        with TemporaryDirectory() as folder:
            store = Path(folder)
            model = "example:small"
            self.assertFalse(model_downloaded(store, model))
            manifest = store / "manifests/registry.ollama.ai/library/example/small"
            manifest.parent.mkdir(parents=True)
            blob = {"digest": "sha256:" + "a" * 64, "size": 4}
            manifest.write_text(json.dumps({"config": blob, "layers": [blob]}))
            self.assertFalse(model_downloaded(store, model))
            (store / "blobs").mkdir()
            path = store / "blobs" / blob["digest"].replace(":", "-")
            path.write_bytes(b"abc")
            self.assertFalse(model_downloaded(store, model))
            path.write_bytes(b"abcd")
            self.assertTrue(model_downloaded(store, model))

    def test_sizes_follow_available_memory_and_cpu(self):
        self.assertIsNone(self.options(ram=1)["chat"])
        self.assertIsNone(self.options(ram=3)["chat"])
        self.assertEqual(self.options(ram=5, threads=2)["chat"]["model"], "qwen3:0.6b")
        self.assertEqual(self.options(ram=6)["chat"]["model"], "qwen3:1.7b")
        self.assertEqual(self.options(ram=10, arch="aarch64")["chat"]["model"], "qwen3:4b")
        self.assertEqual(self.options(ram=24, threads=8)["chat"]["model"], "qwen3:8b")
        self.assertEqual(self.options(ram=40, threads=16)["chat"]["model"], "gpt-oss:20b")
        self.assertIsNone(self.options(ram=24, threads=1)["chat"])
        self.assertIsNone(self.options(ram=24, arch="riscv64")["chat"])
        self.assertIsNone(self.options()["chat"])
        self.assertIsNone(self.options(ram=3)["picture"])
        self.assertFalse(self.options(ram=7)["chat"]["vision"])
        self.assertIsNone(self.options(ram=7)["picture"])
        self.assertEqual(self.options(ram=9)["picture"]["model"], "qwen3-vl:2b")
        self.assertEqual(self.options(ram=3)["speech_model"], "base")
        self.assertEqual(self.options(ram=.4)["speech_model"], "tiny")
        self.assertTrue(self.options(ram=.4)["speech_tight"])

    def test_quick_alternative_fits_same_hardware_and_is_smaller(self):
        for gpu in (0, 40 * GIB):
            plan = describe({}, "x86_64", 8, {"MemAvailable": 32 * GIB}, False, False, gpu)
            self.assertIn(plan["quick"], plan["fitting_models"])
            self.assertEqual(plan["quick"]["use_gpu"], plan["chat"]["use_gpu"])
            self.assertLess(plan["quick"]["download_gb"], plan["chat"]["download_gb"])
        self.assertIsNone(self.options(ram=5, threads=2)["quick"])

    def test_gpu_memory_is_never_added_to_system_ram(self):
        def suggest(ram, vram):
            return describe({}, "x86_64", 4, {"MemAvailable": ram * GIB},
                            False, False, vram * GIB)["chat"]
        self.assertTrue(suggest(4, 14)["needs_gpu"])
        self.assertEqual(suggest(6, 6)["model"], "qwen3:1.7b")
        self.assertIsNone(suggest(1, 24))

    def test_shared_gpu_is_reported_without_counting_its_pool_as_free_vram(self):
        devices = [{"name": "Integrated graphics", "memory_total": GIB // 2,
                    "memory_used": GIB // 2, "shared_total": 96 * GIB}]
        with patch("happy_bot.system_monitor.gpu_info", return_value=devices), patch(
                "happy_bot.system_monitor.memory_info", return_value={"MemAvailable": GIB}):
            result = options()
        self.assertTrue(result["gpu_shared"])
        self.assertEqual(result["gpu_name"], "Integrated graphics")
        self.assertEqual(result["gpu_free_gib"], 0)
        self.assertIsNone(result["chat"])

    def test_clean_machine_with_unified_gpu_and_no_ollama(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "class/drm/card1/device/drm/renderD128").mkdir(parents=True)
            node = root / "class/kfd/kfd/topology/nodes/1"
            node.mkdir(parents=True)
            (node / "properties").write_text("drm_render_minor 128\nlocal_mem_size 0\nsimd_count 80\ngfx_target_version 110501\n")
            gpu = {"id":"drm:card1", "name":"integrated", "memory_total":GIB // 2,
                   "memory_used":GIB // 2, "shared_total":96*GIB, "shared_used":26*GIB}
            fields = kfd_node(gpu, root)
            self.assertEqual(fields["simd_count"], "80")
            self.assertEqual(kfd_node({**gpu, "id":"drm:card2"}, root), {})
            with patch("happy_bot.setup_options.shutil.disk_usage") as disk, patch(
                    "happy_bot.setup_options.kfd_node", return_value=fields), patch(
                    "happy_bot.system_monitor.gpu_info", return_value=[gpu]), patch(
                    "happy_bot.system_monitor.memory_info", return_value={"MemAvailable":60*GIB}), patch(
                    "happy_bot.setup_options.platform.machine", return_value="x86_64"), patch(
                    "happy_bot.setup_options.shutil.which", return_value=None):
                disk.return_value.free = 240 * GIB
                with patch("happy_bot.ssd_check.current_is_ssd", return_value=True):
                    result = options(root, chat_folder=root)
                    self.assertEqual(result["everyday"]["model"], "qwen4:35b-a3b-q4_K_M")
                    self.assertFalse(result["everyday"]["downloaded"])
                    disk.return_value.free = 10 * GIB
                    self.assertNotIn("everyday", options(root, chat_folder=root))
                disk.return_value.free = 240 * GIB
                with patch("happy_bot.ssd_check.current_is_ssd", return_value=False):
                    self.assertNotIn("everyday", options(root, chat_folder=root))
            self.assertEqual(result["gpu_budget_gib"], 56)
            self.assertTrue(result["shared_budget"])
            self.assertTrue(result["chat"]["vision"])
            self.assertLess(result["lighter"]["download_gb"], result["chat"]["download_gb"])
            self.assertFalse(result["ollama"])

    def test_compatible_cards_scale_up_and_deduplicate(self):
        cards = [{"id": f"GPU-{i}", "driver": "nvidia", "compute_cap": "8.6", "driver_version": "580.12",
                  "memory_total": 12 * GIB, "memory_used": 0} for i in range(18)]
        with patch.dict("os.environ", {}, clear=True):
            for count, expected_budget, expected_model in (
                    (1, 12, "qwen3.5:9b-q4_K_M"), (2, 22, "ministral-3:14b"), (4, 44, "qwen3.8:27b-q4_K_M"),
                    (9, 99, "gpt-oss:120b"), (18, 198, "qwen3:235b")):
                with self.subTest(count=count):
                    _, budget, largest, n, shared = gpu_plan(cards[:count] + [cards[0]], 16 * GIB)
                    self.assertEqual((budget // GIB, largest // GIB, n, shared), (expected_budget, 12, count, False))
                    result = describe({}, "x86_64", 8, {"MemAvailable": 16 * GIB}, False, False, budget, single_vram=largest)
                    self.assertEqual(result["chat"]["model"], expected_model)
                    self.assertEqual(result["chat"]["split_gpu"], count > 1)
                    self.assertIn("granite4:3b", [m["model"] for m in result["fitting_models"]])
            with patch.dict("os.environ", {"CUDA_VISIBLE_DEVICES": "-1"}):
                self.assertEqual(gpu_plan(cards, 16 * GIB)[1], 0)
            with patch.dict("os.environ", {"CUDA_VISIBLE_DEVICES": "GPU-0"}):
                self.assertEqual(gpu_plan(cards, 16 * GIB)[1], 12 * GIB)

    def test_different_backends_and_shared_ram_are_separate(self):
        amd = {"id": "drm:card0", "driver": "amdgpu", "memory_total": 12*GIB, "memory_used": 0}
        cuda = {**amd, "id": "GPU-1", "driver": "nvidia", "compute_cap": "8.6", "driver_version": "580"}
        apu = {**amd, "id": "drm:card1", "memory_total": GIB, "shared_total": 16*GIB, "shared_used": 0}
        nodes = {amd["id"]: {"local_mem_size": str(12*GIB), "gfx_target_version": "110000"},
                 apu["id"]: {"local_mem_size": "0", "simd_count": "80", "gfx_target_version": "110501"}}
        with patch.dict("os.environ", {}, clear=True), patch("happy_bot.setup_options.kfd_node", side_effect=lambda d: nodes.get(d["id"], {})):
            self.assertEqual(gpu_plan([amd, cuda, apu], 24*GIB)[1:], (16*GIB, GIB, 1, True))
            self.assertEqual(gpu_plan([amd, cuda], 24*GIB)[1:], (12*GIB, 12*GIB, 1, False))
            self.assertEqual(gpu_plan([{**cuda, "driver_version": "460"}], 24*GIB)[1], 0)

    def test_two_amd_cards_use_only_their_free_memory(self):
        cards = [{"id": f"drm:card{i}", "driver": "amdgpu", "memory_total": 12*GIB, "memory_used": 2*GIB}
                 for i in (1, 10)]
        with patch.dict("os.environ", {}, clear=True), patch("happy_bot.setup_options.kfd_node",
                return_value={"gfx_target_version": "110001", "local_mem_size": str(12*GIB)}):
            self.assertEqual(gpu_plan(cards, 24*GIB)[1:], (18*GIB, 10*GIB, 2, False))

    def test_small_disk_favors_smaller_download(self):
        result = describe({}, "x86_64", 32, {"MemAvailable": 64 * GIB}, False, False,
                          48 * GIB, disk_free=5 * GIB)
        self.assertEqual(result["chat"]["model"], "qwen3:4b")

    def test_package_guidance_for_plasma_distributions(self):
        for os_id, like, expected in (("cachyos", "arch", "arch"), ("arch", "", "arch"),
                                      ("fedora", "", "fedora"), ("debian", "", "deb"),
                                      ("neon", "ubuntu debian", "deb"),
                                      ("opensuse-tumbleweed", "", "suse"), ("nixos", "", "upstream")):
            with self.subTest(os=os_id):
                self.assertEqual(self.options(os_id, like)["package_hint"], expected)
