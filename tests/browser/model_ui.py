"""Exercise model settings and chat status with Chromium and an offline WebUI."""

import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from parallax.web.server import WebApplication, make_handler


class ModelUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.app = WebApplication(root, root / "skills")
        self.base = "https://notes.example/v1"
        self.app.store.save_settings({"base_url": self.base, "model": "notes-custom"})
        self.chat = self.app.store.create_conversation("课程笔记", [])
        self.app.store.add_message(self.chat, "user", "核对标题")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        context = self.browser.new_context()
        self.addCleanup(context.close)
        self.page = context.new_page()
        errors = []
        self.page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])
        self.page.route("https://**/*", lambda route: route.abort())
        self.lookups = []
        self.turns = []

        def models(route):
            self.lookups.append(route.request.post_data_json)
            route.fulfill(json={"models": ["notes-small", "notes-large"]})

        def turn(route):
            self.turns.append(route.request.post_data_json)
            route.fulfill(status=503, json={"error": "模拟服务暂不可用"})

        self.page.route("**/api/models", models)
        self.page.route(f"**/api/conversations/{self.chat}/messages", turn)
        self.page.goto(f"http://127.0.0.1:{server.server_port}")
        expect(self.page.locator("#composer-model")).to_have_text("notes-custom")

    def open_settings(self):
        self.page.locator("#settings-open").click()
        expect(self.page.locator("#settings")).to_be_visible()

    def open_chat(self):
        self.page.get_by_role("button", name="课程笔记", exact=False).click()
        expect(self.page.locator("#chat-title")).to_have_text("课程笔记")
        expect(self.page.locator(".message.user")).to_be_visible()

    def save(self):
        self.page.locator("#settings-save").click()
        expect(self.page.locator("#settings")).to_be_hidden()

    def test_explicit_detection_keeps_custom_model_and_resets_on_reopen(self):
        self.open_settings()
        key = self.page.locator("#api-key")
        model = self.page.locator("#model")
        key.fill("demo-key")
        model.fill("notes-manual")
        model.press("Tab")
        self.assertEqual(self.lookups, [])
        self.page.locator("#detect-models").click()
        expect(self.page.locator("#model-options option")).to_have_count(2)
        expect(model).to_have_value("notes-manual")
        expect(self.page.locator("#model-status")).to_contain_text("已保留填写的值")
        self.assertEqual(self.lookups, [{"base_url": self.base, "api_key": "demo-key"}])
        model.fill("")
        self.page.locator("#detect-models").click()
        expect(model).to_have_value("notes-small")
        self.page.keyboard.press("Escape")
        self.open_settings()
        expect(model).to_have_value("notes-custom")
        expect(self.page.locator("#model-options option")).to_have_count(0)
        expect(self.page.locator("#model-status")).to_contain_text("手动填写")

    def test_discovery_from_a_previous_address_cannot_change_the_form(self):
        self.open_settings()
        pending = []
        self.page.route("**/api/models", lambda route: pending.append(route))
        with self.page.expect_request("**/api/models"):
            self.page.locator("#detect-models").click()
        expect(self.page.locator("#model-status")).to_contain_text("正在读取")
        self.page.locator("#base-url").fill("https://notes.example/second")
        self.page.locator("#model").fill("notes-second")
        with self.page.expect_response("**/api/models"):
            pending[0].fulfill(json={"models": ["old-list"]})
        expect(self.page.locator("#model")).to_have_value("notes-second")
        expect(self.page.locator("#model-options option")).to_have_count(0)
        expect(self.page.locator("#detect-models")).to_be_enabled()
        expect(self.page.locator("#model-status")).to_contain_text("当前接口")

    def test_session_key_follows_saved_endpoint_and_survives_cancel(self):
        self.open_settings()
        key = self.page.locator("#api-key")
        base = self.page.locator("#base-url")
        key.fill("demo-key")
        self.save()
        self.page.reload()
        self.open_settings()
        base.fill(self.base + "/")
        expect(key).to_have_value("demo-key")
        base.fill("https://notes.example/other")
        expect(key).to_have_value("")
        key.fill("unsaved-value")
        self.page.keyboard.press("Escape")
        self.open_settings()
        expect(key).to_have_value("demo-key")
        self.page.keyboard.press("Escape")
        self.open_chat()
        draft = self.page.locator("#message")
        draft.fill("请核对课程笔记。")
        with self.page.expect_response("**/messages"):
            self.page.locator("#send").click()
        self.assertEqual(self.turns[-1]["api_key"], "demo-key")
        # Another tab changed the shared endpoint, while this tab retains its own session.
        self.app.store.save_settings({"base_url": "https://notes.example/other"})
        self.open_settings()
        expect(key).to_have_value("")
        self.page.keyboard.press("Escape")
        with self.page.expect_response("**/messages"):
            self.page.locator("#send").click()
        self.assertEqual(self.turns[-1]["api_key"], "")
        expect(draft).to_have_value("请核对课程笔记。")
        self.assertNotIn("demo-key", self.app.store.settings().values())

    def test_legacy_session_key_requires_a_new_endpoint_binding(self):
        self.page.evaluate("sessionStorage.setItem('apiKey', 'legacy-demo')")
        self.page.reload()
        self.open_settings()
        expect(self.page.locator("#api-key")).to_have_value("")
        expect(self.page.locator("#model-status")).to_contain_text("重新输入")
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('apiKey')"))
        self.page.locator("#api-key").fill("new-demo-key")
        self.save()
        self.open_settings()
        expect(self.page.locator("#api-key")).to_have_value("new-demo-key")
        expect(self.page.locator("#model-status")).to_contain_text("手动填写")

    def test_read_retry_keeps_draft_and_displays_a_failed_reply(self):
        answer = self.app.store.add_message(self.chat, "assistant", "", "running")
        self.open_chat()
        status = self.page.locator("#run-state")
        expect(status).to_have_text("等待 AI 回复")
        draft = self.page.locator("#message")
        draft.fill("稍后再问的笔记问题")
        detail = f"**/api/conversations/{self.chat}"
        self.page.route(detail, lambda route: route.fulfill(status=503, json={"error": "暂时断线"}))
        expect(status).to_have_text("读取中断")
        expect(self.page.locator("#send")).to_be_disabled()
        self.page.unroute(detail)
        self.page.route(detail, lambda route: route.fulfill(content_type="text/html", body="离线"))
        retry = self.page.get_by_role("button", name="重新读取")
        with self.page.expect_response(detail):
            retry.click()
        expect(self.page.locator("#notice")).to_contain_text("无法读取的响应")
        expect(self.page.locator(".message.user")).to_contain_text("核对标题")
        self.app.store.update_message(answer, "这一条回复未完成。", "error")
        self.page.unroute(detail)
        retry.click()
        expect(status).to_have_text("上次回复失败")
        expect(self.page.locator(".message.error")).to_contain_text("这一条回复未完成。")
        expect(self.page.locator("#retry-read")).to_be_hidden()
        expect(self.page.locator("#send")).to_be_enabled()
        expect(draft).to_have_value("稍后再问的笔记问题")
        self.assertEqual(self.turns, [])

    def test_text_edited_during_submission_stays_in_the_composer(self):
        self.open_chat()
        pending = []
        self.page.route("**/messages", lambda route: pending.append(route))
        draft = self.page.locator("#message")
        draft.fill("课程笔记")
        with self.page.expect_request("**/messages"):
            self.page.locator("#send").click()
        expect(self.page.locator("#run-state")).to_have_text("正在发送")
        expect(self.page.locator("#send")).to_be_disabled()
        draft.fill("课程笔记\n")
        with self.page.expect_response("**/messages"):
            pending[0].fulfill(status=202, json={"response_id": "local-fixture"})
        expect(self.page.locator("#send")).to_be_enabled()
        expect(draft).to_have_value("课程笔记\n")

    def test_answer_headings_lists_and_fenced_text_on_mobile(self):
        answer = (
            "## 阅读计划\n先读第 3 章。\n3. 复核笔记\n4. 写摘要\n"
            "- 保留原文\n  第二行\n\n````text\n<em>原文</em>\n```\n````\n下一段。"
        )
        self.app.store.add_message(self.chat, "assistant", answer)
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.page.locator("#menu-toggle").click()
        self.open_chat()
        body = self.page.locator(".message.assistant .message-body")
        expect(body.get_by_role("heading", name="阅读计划", exact=True)).to_be_visible()
        expect(body.locator("p")).to_have_text(["先读第 3 章。", "下一段。"])
        expect(body.locator("ol")).to_have_attribute("start", "3")
        expect(body.locator("ol li")).to_have_text(["复核笔记", "写摘要"])
        self.assertEqual(body.locator("ul li").text_content(), "保留原文\n第二行")
        self.assertEqual(body.locator("pre code").text_content(), "<em>原文</em>\n```\n")
        expect(body.locator("em")).to_have_count(0)
        self.assertTrue(self.page.evaluate(
            "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
        ))


if __name__ == "__main__":
    unittest.main()
