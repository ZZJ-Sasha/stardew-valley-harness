"""默认在模拟农场验收网页。--live-v6 会通过已启动的本机面板打理真实实验档。"""

import argparse
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from agent.runners import care, production, watering
from tests.pixel_farm import PixelFarm
from tests.test_batch import reply as water_reply
from tests.test_care_runner import MixedFarm
from tests.test_care_runner import reply as care_reply
from tests.test_journey import JourneyFarm
from tests.test_production_runner import reply
from tests.test_runner import SimFarm
from web.app import HOST, create_app

ORIGIN = "http://" + HOST


def scenario(browser, game, folder, *, width=375):
    with ExitStack() as ctx:
        for module, fake in [(production, reply), (watering, water_reply), (care, care_reply)]:
            ctx.enter_context(patch.object(module, "Bailian", return_value=Mock(complete=Mock(side_effect=fake))))
        ctx.enter_context(patch("agent.llm.bailian.project_key", side_effect=AssertionError("禁止访问真实模型")))
        ctx.enter_context(patch("time.sleep"))
        ctx.enter_context(patch("builtins.print"))
        root = Path(ctx.enter_context(TemporaryDirectory()))
        client = ctx.enter_context(TestClient(create_app(game, root), base_url=ORIGIN))
        page = browser.new_page(viewport={"width":width,"height":840}, reduced_motion="reduce")
        ctx.callback(page.close)
        errors = []
        page.set_default_timeout(6000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))

        def request(route):
            req = route.request
            if not req.url.startswith(ORIGIN + "/"):
                errors.append(req.url)
                return route.abort()
            r = client.request(req.method, req.url, content=req.post_data_buffer,
                               headers={k:v for k,v in req.headers.items() if k in ("origin","content-type","sec-fetch-site")})
            route.fulfill(status=r.status_code, body=r.content, headers=dict(r.headers))

        page.route("**/*", request)

        def shot(name):
            assert page.locator("body").evaluate("(b) => b.scrollWidth <= innerWidth"), name
            assert not errors, errors
            if folder:
                page.screenshot(path=folder/(name+".png"), full_page=True)

        def click(text):
            page.get_by_role("button",name=text,exact=True).click()

        page.goto(ORIGIN)
        expect(page.get_by_text("今天的农场")).to_be_visible()
        if isinstance(game, PixelFarm):
            page.get_by_text("帮我打理农场").click()
            expect(page.get_by_text("打理完成")).to_be_visible()
            click("返回首页")
            banner = page.locator(".banner")
            expect(banner).to_be_visible()
            for w in (375, 448):
                page.set_viewport_size({"width": w, "height": 844})
                assert banner.evaluate("(b) => b.scrollWidth <= b.clientWidth"), "去种植按钮挤出提示栏"
                shot(f"after-care-{w}")
            click("去种植")
            purchase = page.get_by_text("补买并种植 5 格 · 60 金")
            expect(purchase).to_be_visible()
            page.route("**/api/tasks/current", lambda route: route.abort())
            expect(page.get_by_text("正在重新连接")).to_be_visible()
            expect(purchase).to_have_count(0)
            page.unroute("**/api/tasks/current")
            expect(page.get_by_text("今天的农场")).to_be_visible()
            expect(page.locator("#link")).to_have_text("已连接")
            expect(page.locator("#notice")).to_be_hidden()
            assert game.player["Money"] == 500
            return

        if isinstance(game, MixedFarm):
            page.get_by_text("帮我打理农场").click()
            expect(page.get_by_text("打理完成")).to_be_visible()
            expect(page.get_by_text("6 株")).to_be_visible()
            expect(page.get_by_text("4 株")).to_be_visible()
            shot("care")
            click("返回首页")
            expect(page.get_by_text("今天已经打理好了")).to_be_visible()
            return

        if type(game) is SimFarm:
            for heading in ("浇水完成", "下一步怎么做？"):
                page.locator("#text").fill("浇上排最右三株")
                click("发送任务")
                expect(page.get_by_text(heading)).to_be_visible()
                if heading == "浇水完成":
                    click("返回首页")
            assert game.raw["WaterLeft"] == 37
            click("继续往左浇三株")
            expect(page.get_by_text("浇水完成")).to_be_visible()
            assert game.raw["WaterLeft"] == 34
            assert not errors, errors
            return

        shot("home")
        page.set_viewport_size({"width":1024,"height":850})
        shot("desktop")
        page.set_viewport_size({"width":375,"height":812})
        click("浇水")
        expect(page.get_by_text("5 / 5 株")).to_be_visible()
        click("下排幼苗")
        expect(page.get_by_text("1 / 1 株")).to_be_visible()
        click("取消")
        click("收获")
        click("防风草")
        expect(page.get_by_text("这里没有成熟的目标作物。")).to_be_visible()
        click("羽衣甘蓝")
        expect(page.get_by_text("1 / 1 株")).to_be_visible()
        click("取消")
        click("更多操作")
        click("只播种")
        expect(page.get_by_text("开始只播种")).to_be_visible()
        click("取消")
        click("种植")
        expect(page.get_by_text("补买并种植 5 格 · 60 金")).to_be_visible()
        shot("grow")
        click("增加数量")
        expect(page.get_by_text("补买并种植 6 格 · 80 金")).to_be_visible()
        click("羽衣甘蓝")
        expect(page.get_by_text("补买并种植 6 格 · 420 金")).to_be_visible()
        click("取消")
        click("买种子")
        expect(page.get_by_text("购买 3 颗种子 · 60 金")).to_be_visible()
        click("取消")
        assert game.player["Money"] == 500
        page.locator("#text").fill("帮我种五格防风草")
        page.locator("#text").press("Enter")
        expect(page.get_by_text("确认这次安排")).to_be_visible()
        shot("confirm")
        assert game.player["Money"] == 500
        reached, release = Event(), Event()
        wait = game.wait_open

        def wait_for_user():
            reached.set()
            assert release.wait(15)
            wait()

        game.wait_open = wait_for_user
        try:
            click("补买并种植 5 格 · 60 金")
            assert reached.wait(5)
            page.reload()
            expect(page.get_by_text("等待 09:00 开门")).to_be_visible()
            shot("waiting")
            click("停止任务")
            expect(page.get_by_text("正在核实最后一个动作",exact=False)).to_be_visible()
        finally:
            release.set()
        expect(page.get_by_text("任务已停止")).to_be_visible()
        click("查看剩余任务")
        shot("resume")
        click("继续完成任务")
        click("继续完成 · 60 金")
        expect(page.get_by_text("上次任务已完成")).to_be_visible()
        shot("done")
        assert game.player["Money"] == 440
        click("返回首页")
        click("种植")
        click("核对上次结果")
        expect(page.get_by_text("已复查上次任务")).to_be_visible()
        assert game.player["Money"] == 440
        click("返回首页")
        # 让切档后的手动刷新与一次尚未完成的进度轮询重叠。
        held = []
        page.route("**/api/tasks/current", lambda route: held.append(route), times=1)
        with page.expect_request("**/api/tasks/current"):
            pass
        for _ in range(50):
            if held:
                break
            page.wait_for_timeout(20)
        assert held, "没有拦截到进度轮询"
        game.__init__()
        game.raw["LoadId"] = "d"*32
        click("重新检查游戏")
        held[0].fallback()
        expect(page.get_by_text("500", exact=True)).to_be_visible()
        click("种植")
        click("只用已有种子，种 2 格")
        expect(page.get_by_text("部分完成")).to_be_visible()
        expect(page.get_by_text("2 / 5 格")).to_be_visible()
        assert game.player["Money"] == 500
        click("返回首页")
        click("买种子")
        click("购买 3 颗种子 · 60 金")
        expect(page.get_by_text("种子已买好")).to_be_visible()
        assert game.player["Location"] == "SeedShop"
        click("回农场")
        expect(page.get_by_text("已回到农场")).to_be_visible()
        assert game.player["Location"] == "Farm"
        game.raw.update(SaveId="blocked")
        click("重新检查游戏")
        expect(page.get_by_text("仅支持实验存档",exact=False)).to_be_visible()
        expect(page.locator("#command")).to_have_count(0)
        assert not errors, errors


def live_care(browser, folder):
    """通过实际 HTTP 和游戏回读确认 V6 一键打理，再无保存重载。"""
    from game.adapter import StarDojoAdapter
    from game.observation import inspect
    from runtime.lock import game_lock
    from tests import live_v6
    from tests.live_panel import check, exit_sample

    game = StarDojoAdapter()
    with game_lock():
        initial = game.observe()
        live_v6.check_initial(initial)
        before = inspect(initial)
    page = browser.new_page(viewport={"width":375, "height":812}, reduced_motion="reduce")
    page.goto(ORIGIN)
    expect(page.get_by_text("今天的农场")).to_be_visible()
    check(page.locator(".figure b").all_inner_texts() == ["1", "5", "10"], "页面初始数量异常。")
    if folder:
        page.screenshot(path=folder/"initial.png", full_page=True)
    page.get_by_role("button", name="种植", exact=True).click()
    expect(page.get_by_text("补买并种植 5 格 · 60 金")).to_be_visible()
    if folder:
        page.screenshot(path=folder/"quote.png", full_page=True)
    page.get_by_text("取消", exact=True).click()
    with game_lock():
        check(inspect(game.observe()) == before, "取消报价后游戏状态已变化。")
    page.get_by_text("帮我打理农场").click()
    page.get_by_role("heading", name="打理完成").wait_for(timeout=120_000)
    expect(page.get_by_text("1 株", exact=True)).to_be_visible()
    expect(page.get_by_text("5 株", exact=True)).to_be_visible()
    expect(page.get_by_role("button",name="去种植")).to_be_visible()
    if folder:
        page.screenshot(path=folder/"result.png", full_page=True)
    page.close()
    with game_lock():
        raw = game.observe()
        after = inspect(raw)
        check(before.load_id == after.load_id and before.money == after.money == 500
              and after.seeds() == before.seeds() and before.water_left - after.water_left == 5
              and before.stamina - after.stamina == 10 and after.products()["250"] > before.products()["250"]
              and after.crops == {tile: (seed, True) for tile, (seed, _) in before.crops.items() if tile != (59, 18)},
              "V6 收获、浇水或资源变化不符合预期。")
        print("V6 实机浏览器打理通过，收获 1 株，浇水 5 株，金币 500。")
        exit_sample(game, raw)
        fresh = live_v6.load_sample(game)
        check(fresh["LoadId"] != before.load_id, "重新读档校验未通过。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shots",type=Path)
    parser.add_argument("--live-v6", action="store_true", help="实际控制已加载的 V6 初始档，会调用百炼，成功后不保存重载。")
    args = parser.parse_args()
    folder = args.shots
    if folder:
        folder.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            if args.live_v6:
                live_care(browser, folder)
            else:
                scenario(browser, JourneyFarm(), folder)
                scenario(browser, PixelFarm(0), folder, width=448)
                scenario(browser, MixedFarm(), folder)
                scenario(browser, SimFarm(), folder)
        finally:
            browser.close()
    print("面板浏览器验收通过。")


if __name__ == "__main__":
    main()
