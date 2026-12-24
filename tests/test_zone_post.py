import asyncio
import functools
import hashlib
import io
import json
import unittest
from unittest.mock import patch

import httpx
from ehforwarderbot import MsgType
from PIL import Image

from efb_qq_plugin_go_cqhttp.GoCQHttp import GoCQHttp
from efb_qq_plugin_go_cqhttp.MsgDecorator import QQMsgProcessor

POST = "0123456789abcdef01234567"
TAG = "3f13931f-0000-11f1-a5eb-525400461000"
LINK = f"https://mobile.qzone.qq.com/l?a=311&i={POST}&sharetag={TAG}&u=10001&sg=84&g=1502"
CARD_LINK = (
    f"https://mobile.qzone.qq.com/l?a=311&banner_type=0&i={POST}&sharetag={TAG}&u=10001&sg=84&loginfrom=4&g=1502"
)
HEAD = "【QQ空间】小明 2026-12-24 15:18:13"
CHECKED_LINK = "https%3A//www.urlshare.cn/umirror_url_check?url=https%253A%252F%252Fexample.com%252Fs%252F1&x=1"


def media(path):
    """What QQ sends for a picture (one of its own for each address), a GIF or a video."""
    if "video" in path:
        return b"\0\0\0\x18ftypmp42\0\0\0\0mp42isom" + bytes(64)
    data = io.BytesIO()
    number = int(path.rpartition("/")[2])
    Image.new("RGB", (2, 2), (number, 0, 0)).save(data, format="GIF" if "gif" in path else "PNG")
    return data.getvalue()


def picture(address, video=""):
    return {"photourl": {"1": {"url": address}}, "videodata": {"videourl": video}}


def cells(name, text, pictures=(), **more):
    post = {"cell_comm": {"time": 1798096693}, "cell_userinfo": {"user": {"nickname": name}}, **more}
    if text:
        post["cell_summary"] = {"summary": text}
    if pictures:
        post["cell_pic"] = {"picdata": list(pictures)}
    return post


def page(post, ret=0, message=""):
    answer = json.dumps({"ret": ret, "code": ret, "message": message, "data": post}, ensure_ascii=False)
    return f"<script>var FrontPage = {{loginUin : 'NaN',module : \"detail\",data   : {answer},times  : {{}}}};</script>"


class ZonePostTest(unittest.IsolatedAsyncioTestCase):
    """A QQ Zone card has only the start of the post and one picture; the post's public page has all of it."""

    def setUp(self):
        self.client = GoCQHttp.__new__(GoCQHttp)
        self.client.msg_decorator = QQMsgProcessor(self.client)
        self.client.file_size_limit_bytes = 50 * 1024 * 1024
        self.hosts = []
        transport = httpx.MockTransport(self.answer)
        patcher = patch("httpx.AsyncClient", functools.partial(httpx.AsyncClient, transport=transport))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def answer(self, request):
        self.hosts.append(request.url.host)
        if request.url.host == "mobile.qzone.qq.com":
            self.assertEqual(str(request.url), LINK)
            return httpx.Response(302, headers={"location": "https://h5.qzone.qq.com/ugc/share/?appid=311"})
        if request.url.host == "h5.qzone.qq.com":
            if self.page is None:
                await asyncio.Event().wait()
            return httpx.Response(200, html=self.page)
        if request.url.path == "/psc/broken":
            if self.broken is None:
                await asyncio.Event().wait()
            status, headers = self.broken
            return httpx.Response(status, headers=headers)
        return httpx.Response(200, content=media(request.url.path))

    async def deliver(self, card_link=CARD_LINK, app="miniapp", bizsrc="qzone.shuoshuosharepicture"):
        meta = {"title": "「全文的开头...", "tag": "QQ空间", "preview": "https://m.qpic.cn/1", "jumpUrl": card_link}
        if app == "news":
            meta.update(title="小明的说说", desc="全文的开头...", pcJumpUrl=card_link)
            meta["jumpUrl"] = "mqqapi://qzoneschema/?schema="
        name = {"miniapp": "com.tencent.miniapp.lua", "news": "com.tencent.tuwen.lua"}[app]
        card = {"app": name, "view": app, "bizsrc": bizsrc, "meta": {app: meta}}
        messages = await self.client.call_msg_decorator("json", {"data": json.dumps(card)})
        for message in messages:
            if message.file:
                self.addCleanup(message.file.close)
        return messages

    async def test_the_whole_text_and_every_picture_arrive_in_order(self):
        for count in (1, 11, 42):
            with self.subTest(count):
                paths = [f"/psc/{number}" for number in range(count)]
                self.page = page(cells("小明", "全文", [picture(f"https://m.qpic.cn{path}") for path in paths]))
                text, *pictures = await self.deliver()

                self.assertEqual((text.type, text.text), (MsgType.Text, f"{HEAD}\n\n全文\n\n{LINK}"))
                self.assertEqual({message.type for message in pictures}, {MsgType.Image})
                # The names by which the image backup knows these pictures
                names = [f"{hashlib.md5(media(path)).hexdigest()}.image.png" for path in paths]
                self.assertEqual([message.filename for message in pictures], names)

    async def test_text_only(self):
        self.page = page(cells("小明", "全文"))
        (message,) = await self.deliver(app="news", bizsrc="qzone.shuoshuoshareonlytext")

        self.assertEqual(message.text, f"{HEAD}\n\n全文\n\n{LINK}")

    async def test_a_repost_has_the_original_and_readable_text(self):
        text = "[em]e100[/em][em]e400867[/em][em]e10311[/em][em]e499999[/em] @{uin:10002,nick:小红%2C,who:1}"
        text += f"\n{{url:{CHECKED_LINK},text:网页链接}} {{url:https%3A//example.com/2,text:https%3A//example.com/2}}"
        original = cells("小刚", "原文", [picture("https://m.qpic.cn/psc/1")])
        self.page = page(cells("小明", text, cell_original=original))
        message, image = await self.deliver()

        readable = "🙂😭[打call][表情] @小红,\n网页链接 https://example.com/s/1 https://example.com/2"
        self.assertEqual(message.text, f"{HEAD}\n\n{readable}\n\n【转发】小刚\n\n原文\n\n{LINK}")
        self.assertEqual(image.type, MsgType.Image)

    async def test_videos_and_gifs(self):
        video = "https://photovideo.photo.qq.com/video.mp4"
        pictures = [picture("https://m.qpic.cn/gif/1"), picture("https://m.qpic.cn/psc/2", video)]
        self.page = page(cells("小明", "", pictures, cell_video={"videourl": video}))
        messages = await self.deliver()

        kinds = [MsgType.Text, MsgType.Video, MsgType.Animation, MsgType.Video]
        self.assertEqual([message.type for message in messages], kinds)

    async def test_a_post_that_cannot_be_read_leaves_the_card_as_it_is(self):
        pages = {
            "login": "<html><body>登录态失效，请重新登录</body></html>",
            "-4404 已删除": page(None, -4404, "已删除"),
            "no post on the page": "<html></html>",
            "no text or pictures": page(cells("小明", "")),
            "TimeoutError": None,
        }
        for reason, self.page in pages.items():
            with (
                self.subTest(reason),
                patch("efb_qq_plugin_go_cqhttp.MsgDecorator.ZONE_POST_TIMEOUT", 0.5),
                self.assertLogs(level="ERROR") as logs,
            ):
                (picture_card,) = await self.deliver()
                (text_card,) = await self.deliver(app="news", bizsrc="qzone.shuoshuoshareonlytext")

                self.assertEqual(picture_card.text, f"【QQ空间】\n\n「全文的开头...\n\nhttps://m.qpic.cn/1\n{CARD_LINK}")
                self.assertEqual(
                    text_card.text,
                    "[分享] 【QQ空间】\n\n小明的说说\n全文的开头...\n\nmqqapi://qzoneschema/?schema=",
                )
                self.assertEqual([reason in line for line in logs.output], [True, True])

    async def test_missing_pictures_are_counted_in_the_message_and_explained_in_the_log(self):
        addresses = ["https://m.qpic.cn/psc/0", "https://m.qpic.cn/psc/broken", "https://example.com/psc/2"]
        self.page = page(cells("小明", "全文", [picture(address) for address in addresses]))
        for reason, self.broken in (
            ("HTTP 404", (404, {})),
            ("HTTP 403", (403, {})),
            ("exceeds limit", (200, {"Content-Length": "99999999"})),
            ("File downloaded is Empty", (200, {})),
            ("TimeoutError", None),
        ):
            with (
                self.subTest(reason),
                patch("efb_qq_plugin_go_cqhttp.MsgDecorator.ZONE_POST_TIMEOUT", 0.5),
                self.assertLogs(level="ERROR") as logs,
            ):
                message, image = await self.deliver()

                self.assertEqual(message.text, f"{HEAD}\n\n全文\n\n[图片和视频共 3 个，这里有 1 个]\n\n{LINK}")
                self.assertEqual(image.type, MsgType.Image)
                self.assertIn("1 of 3 pictures", logs.output[-1])
                self.assertIn(reason, logs.output[-1])
                self.assertIn("not on a QQ host", logs.output[-1])
                self.assertNotIn("example.com", self.hosts)

    async def test_only_qq_is_asked_whatever_the_card_says(self):
        self.page = page(cells("小明", "全文"))
        await self.deliver(CARD_LINK.replace("mobile.qzone.qq.com", "example.com"))
        self.assertEqual(self.hosts, ["mobile.qzone.qq.com", "h5.qzone.qq.com"])

        self.hosts.clear()
        for value, made_up in ((POST, "../../x"), (TAG, "x@example.com/"), ("u=10001", "u=1&u=10001")):
            with self.subTest(made_up), self.assertLogs(level="ERROR"):
                await self.deliver(CARD_LINK.replace(value, made_up))
        self.assertEqual(self.hosts, [])
