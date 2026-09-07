"""Ảnh nhân vật chỉ đi kèm prompt có GỌI TÊN nhân vật đó (Flow Fast).

Ảnh nhân vật được gán cho cả node, còn prompt thì mỗi câu một cảnh. Trước đây
mọi prompt đều được gửi kèm toàn bộ ảnh, nên một câu chỉ tả nhân vật A vẫn được
Flow dựng thêm hai khuôn mặt B, C mà không ai yêu cầu.
"""
import json
import pathlib
import tempfile
import unittest

from app.automation.platforms import flow_api
from app.automation.platforms.flow_api import characters_named_in

from test_flow_api_driver import BASE_OPTIONS, FakePage, FakeResponse, make_driver


class NamedInTests(unittest.TestCase):
    def test_name_must_appear_in_the_prompt(self):
        slots = [("A", "img-1"), ("B", "img-2")]
        self.assertEqual(characters_named_in("A đứng dậy", slots),
                         [("A", "img-1")])
        self.assertEqual(characters_named_in("B nhìn A", slots), slots)
        self.assertEqual(characters_named_in("một con mèo", slots), [])

    def test_name_is_not_matched_inside_a_longer_word(self):
        """Tên "A" không được ăn nhầm chữ "Anh"/"Cảnh" — đó là chữ khác."""
        slots = [("A", "img-1")]
        self.assertEqual(characters_named_in("Anh ta bỏ đi", slots), [])
        self.assertEqual(characters_named_in("cảnh quay rộng", slots), [])
        self.assertEqual(characters_named_in("cận cảnh A, tóc bay", slots), slots)

    def test_case_and_diacritics(self):
        slots = [("Ánh", "img-1")]
        self.assertEqual(characters_named_in("ÁNH cười", slots), slots)
        # "Ánh" và "Anh" là hai tên khác nhau: dấu không được bỏ qua.
        self.assertEqual(characters_named_in("Anh cười", slots), [])

    def test_multiword_and_punctuated_names(self):
        slots = [("Bé Na", "img-1"), ("[Ông lão]", "img-2")]
        self.assertEqual(characters_named_in("Bé Na chạy", slots),
                         [("Bé Na", "img-1")])
        self.assertEqual(characters_named_in("cảnh [Ông lão] ngồi", slots),
                         [("[Ông lão]", "img-2")])

    def test_nameless_character_is_always_kept(self):
        """Không có tên thì không có gì để đối chiếu -> giữ, đừng vứt lặng lẽ."""
        slots = [("", "img-1"), ("  ", "img-2")]
        self.assertEqual(characters_named_in("bất kỳ prompt nào", slots), slots)


class GateInRunTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.output = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _uploading_page(self):
        page = FakePage()
        original = page.handle

        async def handle(url, kwargs):
            if url == flow_api.UPLOAD_IMAGE_URL:
                page.calls.append(url)
                index = sum(1 for call in page.calls
                            if call == flow_api.UPLOAD_IMAGE_URL)
                return FakeResponse(body=json.dumps(
                    {"mediaGenerationId": f"img-{index}"}).encode())
            return await original(url, kwargs)

        page.handle = handle
        return page

    def _image(self, name: str) -> str:
        path = self.output / name
        path.write_bytes(b"\x89PNG" + b"\0" * 500)
        return str(path)

    def _characters(self):
        return [(self._image("a.png"), "A"),
                (self._image("b.png"), "B"),
                (self._image("c.png"), "C")]

    async def _run(self, prompts, options=None):
        page = self._uploading_page()
        driver = make_driver(page)
        await driver.run(
            profile_id="p1", profile_name="Flow 001", prompts=prompts,
            output_folder=self.output, options={**BASE_OPTIONS, **(options or {})},
            character_images=self._characters())
        return page

    async def test_each_prompt_only_carries_the_characters_it_names(self):
        page = await self._run([(1, "A bước vào phòng"),
                                (2, "A và C nhìn nhau"),
                                (3, "một khu rừng vắng")])
        by_number = {}
        for _name, url, payload in page.submitted:
            request = payload["requests"][0]
            prompt = request["textInput"]["structuredPrompt"]["parts"][0]["text"]
            by_number[prompt] = (url, request.get("referenceImages"))

        self.assertEqual(by_number["A bước vào phòng"],
                         (flow_api.REFERENCE_IMAGES_URL, [{"mediaId": "img-1"}]))
        self.assertEqual(
            by_number["A và C nhìn nhau"],
            (flow_api.REFERENCE_IMAGES_URL,
             [{"mediaId": "img-1"}, {"mediaId": "img-3"}]))
        # Không gọi tên ai -> không ảnh, và phải quay về endpoint t2v.
        self.assertEqual(by_number["một khu rừng vắng"],
                         (flow_api.T2V_URL, None))

    async def test_a_prompt_without_names_falls_back_to_the_t2v_key(self):
        """Khoá r2v kèm danh sách ảnh rỗng là sai nhánh -> phải đổi khoá."""
        page = await self._run([(1, "A ngồi xuống"), (2, "trời mưa")])
        keys = {payload["requests"][0]["textInput"]["structuredPrompt"]
                ["parts"][0]["text"]: payload["requests"][0]["videoModelKey"]
                for _name, _url, payload in page.submitted}
        self.assertEqual(keys["A ngồi xuống"], "veo_3_1_r2v_lite_low_priority")
        self.assertEqual(keys["trời mưa"], "veo_3_1_t2v_lite_low_priority")

    async def test_start_image_role_follows_the_same_gate(self):
        page = await self._run([(1, "B đứng trên đồi"), (2, "biển đêm")],
                               options={"image_role": "start_image"})
        by_url = {}
        for _name, url, payload in page.submitted:
            request = payload["requests"][0]
            prompt = request["textInput"]["structuredPrompt"]["parts"][0]["text"]
            by_url[prompt] = (url, request.get("startImage", {}).get("mediaId"))

        self.assertEqual(by_url["B đứng trên đồi"],
                         (flow_api.START_IMAGE_URL, "img-2"))
        self.assertEqual(by_url["biển đêm"], (flow_api.T2V_URL, None))

    async def test_the_gate_can_be_turned_off(self):
        page = await self._run([(1, "một khu rừng vắng")],
                               options={"match_character_names": False})
        _name, url, payload = page.submitted[0]
        self.assertEqual(url, flow_api.REFERENCE_IMAGES_URL)
        self.assertEqual(payload["requests"][0]["referenceImages"],
                         [{"mediaId": "img-1"}, {"mediaId": "img-2"},
                          {"mediaId": "img-3"}])

    async def test_image_branch_gates_reference_images_too(self):
        page = await self._run([(1, "A cầm ô"), (2, "chỉ có mưa")],
                               options={"model": "Nano Banana 2"})
        inputs = {}
        for _name, _url, payload in page.submitted:
            request = payload["requests"][0]
            prompt = request["structuredPrompt"]["parts"][0]["text"]
            inputs[prompt] = request["imageInputs"]

        self.assertEqual(inputs["A cầm ô"],
                         [{"imageInputType": "IMAGE_INPUT_TYPE_REFERENCE",
                           "name": "img-1"}])
        self.assertEqual(inputs["chỉ có mưa"], [])


if __name__ == "__main__":
    unittest.main()
