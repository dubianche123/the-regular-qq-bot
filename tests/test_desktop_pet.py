"""Optional Qt pet: transparent animated character, proximity palette, bubbles and async requests."""
import importlib.util
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch

HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt
    from PySide6.QtGui import QImage, QMouseEvent, QRegion
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWidgets import QPushButton
    from regular import desktop_pet
    from regular.desktop_pet import PetWidget, SpriteBank
    from regular.pet_brain import EDGE_PEEK, LINES, OWNER_AWAY, Step, TAP_POOL

CSRF = "synthetic-csrf-0123456789"


@unittest.skipUnless(HAS_QT, "optional desktop extra is not installed")
class DesktopPetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen", "REGULAR_REDUCE_MOTION": ""})
        cls.env.start()
        cls.app = QApplication.instance() or QApplication(["regular-pet-tests"])
        cls.sprites = SpriteBank()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def setUp(self):
        self.client = Mock()
        self.t = [100.0]
        self.pet = self.make()

    def make(self, path=None):
        pet = PetWidget(self.client, quit_on_close=False, preferences_path=path, rng=random.Random(4),
                        clock=lambda: self.t[0], sprites=self.sprites)
        for timer in (pet.animation, pet.poll, pet.presence_poll):
            timer.stop()
        return pet

    def tearDown(self):
        self.pet.close()
        self.pet.pool.waitForDone(1000)
        self.app.processEvents()

    def test_near_the_top_the_window_stays_below_the_menu_bar_and_she_is_drawn_higher_inside_it(self):
        # macOS pins a frameless window's top edge under the menu bar; asking for more made her
        # stop short of the top and then jump. The window now stops there and the drawing lifts.
        pet, brain = self.pet, self.pet.brain
        brain.set_ground(0, 1728, 1080, 33)
        brain.mode, brain.vy = "air", 0.0
        for feet in (900, 400, 260, 200, 180):
            brain.y = feet
            pet._sync_windows(force=True)
            self.assertGreaterEqual(pet.y(), 33)
            self.assertGreaterEqual(pet.fx.y(), 33)
            self.assertAlmostEqual(pet.y() + pet.window_anchor().y(), feet, delta=1)
        self.assertGreater(pet.lift, 0)
        brain.y = 900
        pet._sync_windows(force=True)
        self.assertEqual(pet.lift, 0)

    def test_cursor_play_passes_clicks_through_and_restores_the_visible_pet_afterwards(self):
        pet, brain = self.pet, self.pet.brain
        pet.show()
        brain.mode, brain.y = "fly", 500
        pet._sync_windows(force=True)
        position = pet.pos()
        with patch.object(type(brain), "air_play_active", new_callable=PropertyMock) as active:
            active.return_value = True
            pet._sync_windows()
            self.assertTrue(pet.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            self.assertTrue(pet.bubble.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            self.assertTrue(pet.isVisible())
            self.assertEqual(pet.pos(), position)
            # Subsequent animation frames must retain both visibility and input pass-through.
            brain.x += 20
            pet._sync_windows()
            self.assertEqual(pet.x(), position.x() + 20)
            active.return_value = False
            inside = self._input_point(pet)
            with patch.object(desktop_pet.QCursor, "pos", return_value=pet.pos() + inside):
                pet._sync_windows()
            self.assertFalse(pet.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            self.assertFalse(pet.bubble.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            self.assertTrue(pet.isVisible())

    def test_top_descent_updates_the_silhouette_when_lift_invalidates_the_cache(self):
        pet, brain = self.pet, self.pet.brain
        pet.show()
        brain.set_ground(0, 1728, 1080, 33)
        brain.mode, brain.top_peek = "edge_exit", True
        brain.y = 120
        brain._set_clip("fall", self.t[0], restart=True)
        pet._sync_windows(force=True)
        self.assertFalse(pet.mask().isEmpty())
        old_mask = pet.mask()

        before = pet.lift
        # She has fully entered the screen, but her native window is still pinned
        # under the menu bar. Lift changes and invalidates the cached mask key.
        brain.top_peek, brain.y = False, 230
        pet._sync_windows(force=True)
        self.assertGreater(pet.lift, 0)
        self.assertNotEqual(pet.lift, before)
        self.assertFalse(pet.mask().isEmpty())
        self.assertNotEqual(pet.mask(), old_mask)
        self.assertEqual(pet.mask(), pet._input_region)
        self.assertFalse(pet.mask().contains(QPoint(10, 10)))
        brain.mode, brain.y = "ground", brain.floor
        brain._set_clip("idle", self.t[0], restart=True)
        pet._sync_windows(force=True)
        self.assertFalse(pet.mask().isEmpty())

    def _input_point(self, pet):
        bounds = pet._input_region.boundingRect()
        return next(QPoint(x, y) for y in range(bounds.top(), bounds.bottom() + 1)
                    for x in range(bounds.left(), bounds.right() + 1)
                    if pet._input_region.contains(QPoint(x, y)))

    def test_native_input_is_transparent_over_padding_but_keeps_visible_character_and_press(self):
        pet, brain = self.pet, self.pet.brain
        pet.show()
        brain._queue(Step("idle", 60), now=self.t[0], interrupt=True)
        pet._sync_windows(force=True)
        inside = self._input_point(pet)
        blank = QPoint(8, 8)
        self.assertFalse(pet._input_region.contains(blank))
        for local, expected in ((blank, True), (inside, False), (blank, True)):
            with patch.object(desktop_pet.QCursor, "pos", return_value=pet.pos() + local):
                pet._sync_windows()
            self.assertEqual(bool(pet.windowFlags() & Qt.WindowType.WindowTransparentForInput), expected)
            self.assertEqual(pet.cursor().shape(), Qt.CursorShape.ArrowCursor if expected
                             else Qt.CursorShape.OpenHandCursor)
            self.assertFalse(pet.bubble.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            self.assertTrue(pet.isVisible())
        # After a valid press the pointer may leave the art; do not lose the
        # mouse-up or interrupt a drag while it passes through transparent pixels.
        point = pet.pos() + inside
        brain.press(self.t[0], point.x(), point.y())
        with patch.object(desktop_pet.QCursor, "pos", return_value=pet.pos() + blank):
            pet._sync_windows()
            self.assertFalse(pet.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            brain.release(self.t[0] + .1, point.x(), point.y())
            pet._sync_windows()
            self.assertTrue(pet.windowFlags() & Qt.WindowType.WindowTransparentForInput)

    def test_hover_input_changes_keep_the_same_visible_window_and_pixels(self):
        pet, brain = self.pet, self.pet.brain
        brain.place(400)
        brain._queue(Step("idle", 60), now=self.t[0], interrupt=True)
        pet.show()
        pet._sync_windows(force=True)
        self.app.processEvents()
        inside, blank = self._input_point(pet), QPoint(8, 8)
        native_id, handle = pet.winId(), pet.windowHandle()
        baseline, position = pet.grab().toImage(), pet.pos()
        visibility_events = []

        class VisibilityWatcher(QObject):
            def eventFilter(self, watched, event):
                if event.type() in (QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.WinIdChange):
                    visibility_events.append(event.type())
                return False

        watcher = VisibilityWatcher(pet)
        pet.installEventFilter(watcher)
        for local in (blank, inside, blank, inside, blank, inside):
            with patch.object(desktop_pet.QCursor, "pos", return_value=position + local):
                pet._sync_windows()
                self.app.processEvents()
            self.assertIs(pet.windowHandle(), handle)
            self.assertEqual(pet.winId(), native_id)
            self.assertEqual(pet.pos(), position)
            self.assertTrue(pet.isVisible())
            self.assertEqual(pet.grab().toImage(), baseline)
            self.assertEqual(bool(handle.flags() & Qt.WindowType.WindowTransparentForInput),
                             local == blank)
        self.assertEqual(visibility_events, [])

    def test_air_rotation_jump_and_dissolve_keep_a_visible_pixel_mask(self):
        pet, brain = self.pet, self.pet.brain
        pet.show()
        brain.set_ground(0, 1440, 860, 33)
        brain.x, brain.y = 700, 600
        for mode, clip, rotation, dy, fade in (
                ("air", "motion_fall_flutter", 16, 0, None),
                ("drag", "motion_drag_hug", -23, 0, None),
                ("fly", "motion_fly_flap_slow", 5, 0, None),
                ("ground", "hop", 0, -40, None),
                ("ground", "stand_up", 0, 0, (desktop_pet.CLIPS["sit_down"][0], 1, False, .5))):
            with self.subTest(mode=mode, clip=clip):
                brain.mode = mode
                brain._set_clip(clip, self.t[0], restart=True)
                strip, frame, mirrored, transform = brain.pose()
                transform.update(rot=rotation, dy=dy, fade=fade)
                with patch.object(brain, "pose", return_value=(strip, frame, mirrored, transform)):
                    pet._sync_windows(force=True)
                    image = pet.grab().toImage()
                self.assertFalse(pet.mask().isEmpty())
                self.assertFalse(pet.mask().contains(QPoint(10, 10)))
                opaque, missed = 0, 0
                for y in range(0, image.height(), 3):
                    for x in range(0, image.width(), 3):
                        if image.pixelColor(x, y).alpha() > 220:
                            opaque += 1
                            missed += not pet._input_region.contains(QPoint(x, y))
                self.assertGreater(opaque, 300)
                self.assertLess(missed / opaque, .025)

    def test_chat_commands_change_her_own_settings(self):
        """/安静 开、/动效 关 from either chat arrive as command events on the heartbeat."""
        pet, brain = self.pet, self.pet.brain
        pet.apply_command({"kind": "command", "name": "quiet", "enabled": True})
        self.assertTrue(brain.quiet)
        pet.apply_command({"kind": "command", "name": "motion", "enabled": False})
        self.assertFalse(brain.motion)
        pet.apply_command({"kind": "command", "name": "scale", "value": 1.2})
        self.assertEqual(brain.scale, 1.2)
        pet.apply_command({"kind": "command", "name": "quiet", "enabled": "yes"})    # malformed: ignored
        self.assertTrue(brain.quiet)

    def test_breathing_repaints_inside_the_same_mask_and_lowers_her_head(self):
        """Breathing only squashes her downward from the feet: a repaint, never a mask rebuild."""
        pet, brain = self.pet, self.pet.brain
        pet.show()
        brain.set_ground(0, 1440, 860, 33)
        brain.x, brain.y, brain.mode = 700, 860, "ground"
        brain._set_clip("sit_rest", self.t[0], restart=True)
        tops = []
        for breath in (0.0, 0.014):
            strip, frame, mirrored, transform = brain.pose()
            transform["breath"] = breath
            with patch.object(brain, "pose", return_value=(strip, frame, mirrored, transform)):
                pet._sync_windows()
                if breath:
                    self.assertEqual(pet._mask_key, mask_key)
                    self.assertNotEqual(pet._paint_key, paint_key)
                mask_key, paint_key = pet._mask_key, pet._paint_key
                image = pet.grab().toImage()
            tops.append(next(y for y in range(image.height())
                             if any(image.pixelColor(x, y).alpha() > 200 for x in range(0, image.width(), 2))))
        self.assertGreater(tops[1], tops[0])

    def test_fully_hidden_portal_frame_passes_input_without_creating_a_rectangle(self):
        pet, brain = self.pet, self.pet.brain
        pet.show()
        brain.mode, brain.y = "warp", 600
        brain._set_clip("idle", self.t[0], restart=True)
        # The portal keeps only pixels below a plane below the entire window.
        with patch.object(brain, "portal_clip", (brain.y + 1000, "above")):
            pet._sync_windows(force=True)
            self.assertTrue(pet._input_region.isEmpty())
            self.assertTrue(pet.windowFlags() & Qt.WindowType.WindowTransparentForInput)

    def test_ceiling_bubble_moves_beside_her_without_covering_the_body(self):
        pet, brain = self.pet, self.pet.brain
        area = QRect(0, 33, 1440, 827)
        brain.set_ground(0, 1440, 860, 33)
        pet.bubble.resize(210, 64)
        with patch.object(pet, "_screen_for", return_value=area):
            for x in (90, 720, 1350):
                for clip in ("idle", "edge_daily_top_cast", "edge_daily_top_release"):
                    with self.subTest(x=x, clip=clip):
                        brain.x, brain.y = x, 33 + brain.figure
                        brain._set_clip(clip, self.t[0], restart=True)
                        pet._place_bubble()
                        left, top, right, bottom = brain.body_rect()
                        body = QRect(round(left), round(top), round(right - left), round(bottom - top))
                        self.assertFalse(pet.bubble.geometry().intersects(body))
                        self.assertTrue(area.contains(pet.bubble.geometry()))
            brain.place(720)
            brain._set_clip("idle", self.t[0], restart=True)
            pet._place_bubble()
            self.assertLess(pet.bubble.geometry().bottom(), pet.head_global().y())
            self.assertAlmostEqual(pet.bubble.geometry().center().x(), brain.x, delta=1)

    def test_edge_wake_bubble_clears_actual_sprite_ink_at_each_scale(self):
        pet, brain = self.pet, self.pet.brain
        area = QRect(0, 33, 1440, 827)
        sleepers = {"left": "boundary_side_doze", "right": "boundary_side_doze",
                    "bottom": "boundary_bottom_pillow", "top": "boundary_top_sleep"}
        with patch.object(pet, "_screen_for", return_value=area):
            for scale in (0.6, 1.0, 1.5):
                brain.scale = scale
                pet._apply_size()
                brain.set_ground(0, 1440, 860, 33)
                for edge, clip in sleepers.items():
                    brain.x, brain.y = 720, 450
                    brain.mode, brain.hidden_edge, brain.hidden_asleep = "hidden", edge, True
                    brain.facing = -1 if edge == "right" else 1
                    brain.top_peek, brain.bottom_peek = edge == "top", edge == "bottom"
                    brain._hidden_side_y, brain._hidden_clip = 450, clip
                    brain._set_clip(clip, self.t[0], restart=True)
                    brain.x, brain.y = brain._hidden_target()
                    brain._emerge(self.t[0])
                    for _ in range(3):
                        with self.subTest(scale=scale, edge=edge, frame=brain.pose()[1]):
                            pet.step()
                            strip, frame, mirrored, _ = brain.pose()
                            anchor = pet.window_anchor()
                            origin = pet.pos() + QPoint(round(anchor.x() - pet.anchor_pt[0]),
                                                        round(anchor.y() - pet.anchor_pt[1]))
                            ink = self.sprites.region(strip, frame, mirrored, scale).translated(origin)
                            visible = ink.intersected(QRegion(area))
                            overlap = visible.intersected(QRegion(pet.bubble.geometry()))
                            self.assertTrue(overlap.isEmpty(),
                                            f"{strip}:{frame} bubble={pet.bubble.geometry().getRect()} "
                                            f"overlap={overlap.boundingRect().getRect()} ink={visible.boundingRect().getRect()}")
                        self.t[0] += 0.2

    def test_breath_mist_is_visible_only_during_its_scene_and_clears_on_interruption(self):
        pet, brain = self.pet, self.pet.brain
        if "scene_fog_wipe" not in brain.repertoire.actions:
            self.skipTest("viewer sheets not adopted")
        pet.show()
        brain.mode = "ground"
        brain._set_clip("scene_fog_wipe", self.t[0], restart=True)
        self.t[0] += .25
        pet._sync_windows(force=True)
        self.app.processEvents()

        def visible_pixels():
            frame = pet.fx.grab().toImage()
            return sum(frame.pixelColor(x, y).alpha() > 20
                       for y in range(0, frame.height(), 4) for x in range(0, frame.width(), 4))

        self.assertGreater(visible_pixels(), 0)
        brain._set_clip("idle", self.t[0], restart=True)
        pet._sync_windows(force=True)
        self.app.processEvents()
        self.assertEqual(visible_pixels(), 0)

    def test_magic_circles_open_two_click_through_windows_each_and_close_with_the_spell(self):
        pet, brain = self.pet, self.pet.brain
        if not brain._can_warp():
            self.skipTest("spell sheets not adopted")
        pet.show()
        brain.set_ground(0, 1440, 860, 30)
        brain.place(300)
        brain._warp_request = {"x": 1100, "via": "floor", "cause": "spell"}
        brain._queue(Step("warp_cast"), now=self.t[0], interrupt=True)
        layers = set()
        for _ in range(60 * 9):
            self.t[0] += 1 / 60
            pet.step()
            layers.add(len(pet.portal_layer.windows))
            for back, front in pet.portal_layer.windows.values():
                for window in (back, front):
                    self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                                    or bool(window.windowFlags() & Qt.WindowType.WindowTransparentForInput))
                    self.assertGreaterEqual(window.y(), 30)       # never asks to sit above the menu bar
                    window.grab()                                  # both halves paint without errors
        self.assertIn(2, layers)
        self.assertEqual(brain.mode, "ground")
        self.assertEqual(pet.portal_layer.windows, {})

    def test_sinking_into_a_circle_hides_what_is_already_through_the_plane(self):
        pet, brain = self.pet, self.pet.brain
        pet.show()
        brain.set_ground(0, 1440, 860, 30)
        brain.place(600)
        brain.mode = "warp"
        brain.y = brain.floor + brain.figure * 0.5
        brain.portal_clip = (brain.floor, "below")
        pet._sync_windows(force=True)
        image = pet.grab().toImage()
        plane = round(pet.window_anchor().y() - brain.figure * 0.5)
        column = image.width() // 2
        below = [image.pixelColor(column, y).alpha() for y in range(plane + 2, image.height())]
        above = [image.pixelColor(column, y).alpha() for y in range(0, plane - 1)]
        self.assertEqual(max(below), 0)
        self.assertGreater(max(above), 0)                 # her upper body is still drawn
        brain.portal_clip, brain.mode = None, "ground"

    def test_more_menu_offers_magic_and_new_particles_paint(self):
        pet = self.pet
        pet.show()
        pet.show_menu()
        buttons = {button.text(): button for button in pet._menu.findChildren(QPushButton)}
        self.assertIn("变个魔法", buttons)
        with patch.object(pet.brain, "magic") as magic:
            buttons["变个魔法"].click()
        magic.assert_called_once()
        self.assertFalse(pet._menu.isVisible())
        for kind in ("ember", "smoke", "paint", "glyph"):
            pet.brain._burst(self.t[0], kind, 0.3, -0.6, 2)
        pet.fx.show()
        pet.fx.grab()

    def test_a_sigh_is_a_visible_breath_sized_puff(self):
        from regular.pet_brain import Particle
        pet, brain = self.pet, self.pet.brain
        pet.show()
        self.settle()
        brain.particles[:] = [Particle("sigh", 0.2, -0.6, 0.0, 0.0, self.t[0] - 0.4, 1.6)]
        pet._sync_windows(force=True)
        self.assertTrue(pet.fx.isVisible())
        image = pet.fx.grab().toImage()
        inked = [(x, y) for x in range(0, image.width(), 2) for y in range(0, image.height(), 2)
                 if image.pixelColor(x, y).alpha() > 200]
        self.assertTrue(inked)
        width = (max(x for x, _ in inked) - min(x for x, _ in inked)) / image.devicePixelRatio()
        self.assertTrue(brain.figure * 0.08 <= width <= brain.figure * 0.3)   # a breath, not the body-sized poof

    def test_sprite_bank_loads_strips_on_demand_and_evicts_lru(self):
        bank = SpriteBank()
        self.assertEqual(len(bank.frames.cache), 0)
        names = list(bank.frames)
        limit = bank.frames.limit
        self.assertLessEqual(limit, 8)
        for name in names[:limit]:
            bank.frames[name]
        bank.frames[names[0]]
        bank.frames[names[limit]]
        self.assertEqual(len(bank.frames.cache), limit)
        self.assertIn(names[0], bank.frames.cache)
        self.assertNotIn(names[1], bank.frames.cache)
        self.assertEqual(len(bank.frames[names[1]]), bank.frames.strips[names[1]][1])
        for i in range(105):
            bank.pixmap(names[0], 0, False, .5 + i / 200, 1.0)
        self.assertLessEqual(len(bank._cache), 96)
        self.assertLessEqual(bank._cache_bytes, 48 * 1024 * 1024)
        stats = bank.cache_stats()
        self.assertEqual(stats["original_strips"], limit)
        self.assertEqual(stats["scaled_pixmaps"], len(bank._cache))
        self.assertEqual(stats["scaled_bytes"], bank._cache_bytes)
        self.assertGreater(stats["original_bytes"], 0)

    def test_prop_windows_follow_brain_and_close_with_motion(self):
        self.pet.show()
        brain = self.pet.brain
        item_id = brain.props.emit("ball", brain.x, brain.floor - 30, self.t[0])
        self.pet.props.sync()
        window = self.pet.props.windows[item_id]
        self.assertTrue(window.isVisible())
        self.assertEqual(window.width(), 24)
        self.assertFalse(window.mask().contains(QPoint(0, 0)))
        self.pet.set_motion(False)
        self.assertFalse(self.pet.props.windows)
        self.assertFalse(brain.props.items)

    def test_closing_pet_reclaims_prop_windows(self):
        self.pet.show()
        brain = self.pet.brain
        brain.props.emit("gem", brain.x, brain.floor - 30, self.t[0])
        self.pet.props.sync()
        window = next(iter(self.pet.props.windows.values()))
        self.assertTrue(window.isVisible())
        self.pet.close()
        self.assertFalse(self.pet.props.windows)
        self.assertFalse(window.isVisible())

    def test_prop_click_delegates_to_brain(self):
        self.pet.show()
        brain = self.pet.brain
        item_id = brain.props.emit("coin", brain.x, brain.floor - 30, self.t[0])
        self.pet.props.sync()
        window = self.pet.props.windows[item_id]
        with patch.object(brain, "touch_prop", wraps=brain.touch_prop) as touch:
            QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=window.rect().center())
        touch.assert_called_once_with(item_id, self.t[0])
        self.assertFalse(brain.props.items)
        self.assertNotIn(item_id, self.pet.props.windows)

    def test_adopted_library_renders_real_strips_at_multiple_scales(self):
        from regular.pet_repertoire import available
        adopted = available()
        self.assertGreaterEqual(len(adopted), 168)
        for name in ("life_sleep_hug_tail", "life_reply_air_phone", "dragon_magic_snow"):
            with self.subTest(name=name):
                self.assertIn(name, adopted)
                strip, sequence, *_ = desktop_pet.CLIPS[name]
                for scale in (.8, 1.5):
                    pixmap = self.pet.sprites.pixmap(strip, sequence[0], False, scale, 2.0)
                    self.assertFalse(pixmap.isNull())
                    self.assertFalse(self.pet.sprites.region(strip, sequence[0], False, scale).isEmpty())

    def test_prop_native_mouse_drag_follows_multiple_moves_and_releases_with_velocity(self):
        self.pet.show()
        brain = self.pet.brain
        for kind in ("ball", "coin", "gem"):
            with self.subTest(kind=kind):
                brain.props.items.clear()
                brain.props.tick(self.t[0], 0, 800, 0, 800)
                item_id = brain.props.emit(kind, 350, 350, self.t[0])
                self.pet.props.sync()
                window = self.pet.props.windows[item_id]
                item = brain.props.items[0]
                self.assertIn(window.accessibleName(), window.windowTitle())
                def send(kind_, x, y, button, buttons):
                    local = QPointF(x - window.x(), y - window.y())
                    event = QMouseEvent(kind_, local, QPointF(x, y), button, buttons, Qt.KeyboardModifier.NoModifier)
                    self.app.sendEvent(window, event)
                with patch.object(brain, "prop_dragged", create=True) as notified, \
                     patch.object(window, "grabMouse", wraps=window.grabMouse) as grabbed, \
                     patch.object(window, "releaseMouse", wraps=window.releaseMouse) as released:
                    send(QEvent.Type.MouseButtonPress, 350, 350, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
                    self.assertTrue(item.dragging)
                    for x, y in ((370, 360), (390, 380), (420, 390)):
                        self.t[0] += .05
                        send(QEvent.Type.MouseMove, x, y, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
                        self.assertEqual((item.x, item.y), (x, y))
                    send(QEvent.Type.MouseButtonRelease, 420, 390, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
                    notified.assert_called_once()
                    grabbed.assert_called_once_with()
                    released.assert_called_once_with()
                self.assertFalse(item.dragging)
                self.assertGreater(item.vx, 0)
                before = (item.x, item.y)
                brain.props.tick(self.t[0] + .1, 0, 800, 0, 800)
                self.assertNotEqual((item.x, item.y), before)

    def test_prop_decorations_are_click_through_and_short_lived(self):
        self.pet.show()
        brain = self.pet.brain
        for kind in ("star", "orb", "feather"):
            with self.subTest(kind=kind):
                item_id = brain.props.emit(kind, 350, 350, self.t[0])
                self.pet.props.sync()
                window = self.pet.props.windows[item_id]
                self.assertTrue(window.windowFlags() & Qt.WindowType.WindowTransparentForInput)
                self.assertLessEqual(next(item.ttl for item in brain.props.items if item.id == item_id), 7)
        brain.props.tick(self.t[0] + 8, 0, 800, 0, 800)
        self.pet.props.sync()
        self.assertFalse(self.pet.props.windows)

    def test_prop_right_click_returns_toy_through_brain(self):
        self.pet.show()
        brain = self.pet.brain
        item_id = brain.props.emit("gem", 350, 350, self.t[0])
        self.pet.props.sync()
        window = self.pet.props.windows[item_id]
        with patch.object(brain, "return_prop", create=True, side_effect=lambda id, now: brain.props.discard(id, now)) as returned:
            QTest.mouseClick(window, Qt.MouseButton.RightButton, pos=window.rect().center())
        returned.assert_called_once_with(item_id, self.t[0])
        self.assertFalse(brain.props.items)
        self.assertNotIn(item_id, self.pet.props.windows)

    def test_native_care_waits_for_the_shared_panel_and_applies_each_event_once(self):
        self.settle()
        self.pet.csrf = 'synthetic-care-csrf-0123456789'
        with patch.object(self.pet, '_submit') as submit:
            self.pet.feed()
            self.assertEqual(self.pet.brain.warmth, 0)
            self.pet.step()
        self.assertEqual(submit.call_args.args[0], 'care')
        event = {'kind': 'care', 'id': 'care-1', 'ts': 100, 'action': 'feed',
                 'result': 'gain', 'text': '吃饱了，心情也好了。'}
        value = {'care': {'warmth': .26, 'updated_at': 100}, 'care_event': event}
        self.pet._finished('care', {'ok': True, 'value': value})
        self.assertEqual(self.pet.brain.warmth, .26)
        self.assertEqual(self.pet.brain.clip, 'feed_expect')
        self.assertNotEqual(self.pet.brain.bubble.text, event['text'])
        # Accounting is immediate; satisfaction belongs after receiving and eating.
        for _ in range(180):
            self.advance(1 / 30)
            if self.pet.brain.clip == 'feed_content':
                break
        self.assertEqual(self.pet.brain.clip, 'feed_content')
        self.assertEqual(self.pet.brain.bubble.text, event['text'])
        serial = self.pet.brain.bubble.serial
        self.pet.brain.observe(self.t[0], {'care': value['care'], 'events': [event]})
        self.assertEqual(self.pet.brain.bubble.serial, serial)
        # A late pre-feeding presence response must not erase the just-confirmed change.
        self.pet.brain.sync_care({'warmth': 0, 'updated_at': 99}, self.t[0])
        self.assertEqual(self.pet.brain.warmth, .26)

    def test_drop_waits_for_inflight_care_and_connection_without_losing_the_event(self):
        self.settle()
        self.pet.brain.care_requests.append('drop')
        self.pet.csrf = ''
        with patch.object(self.pet, '_submit') as submit:
            self.pet.step()
            self.assertEqual(list(self.pet.brain.care_requests), ['drop'])
            self.pet.csrf = CSRF
            self.pet._jobs['care'] = Mock()
            self.pet.step()
            self.assertEqual(list(self.pet.brain.care_requests), ['drop'])
            self.pet._jobs.pop('care')
            self.pet.step()
            self.assertFalse(self.pet.brain.care_requests)
            submit.assert_called_once()
            submit.call_args.args[1]()
            self.client.care.assert_called_once_with('drop', CSRF)

    def test_status_summary_includes_the_local_mood_change(self):
        brain = self.pet.brain
        brain.presence.known = True
        brain.presence.mood = .1
        brain.warmth = .4
        brain.distress = 0
        self.assertIn('心情不错', self.pet.status_summary())
        brain.warmth = 0
        brain.distress = .5
        self.assertIn('有点烦', self.pet.status_summary())
        self.assertEqual(brain.presence.mood, .1)
        brain.hunger, brain.energy = .85, .2
        brain.care_memory['feed'] = self.t[0]
        summary = self.pet.status_summary()
        self.assertIn('很饿', summary)
        self.assertIn('精力不足', summary)
        self.assertIn('刚被你喂过', summary)

    def advance(self, seconds, fps=30, pet=None):
        pet = pet or self.pet
        for _ in range(int(seconds * fps)):
            self.t[0] += 1 / fps
            pet.step()

    def settle(self):
        """Finish the drop-in entrance and stand idle."""
        self.advance(1.5)
        from regular.pet_brain import Step
        self.pet.brain._queue(Step("idle", 60), now=self.t[0], interrupt=True)
        self.pet.step()

    def ready(self):
        self.pet._finished("session", {"ok": True, "value": {
            "csrf": CSRF, "available": True, "reason": "", "qq_connected": True}})

    def mouse(self, kind, where, *, button=None, buttons=None):
        if button is None:
            button = Qt.MouseButton.LeftButton
        return QMouseEvent(kind, QPointF(10, 10), QPointF(*where), button,
                           button if buttons is None else buttons, Qt.KeyboardModifier.NoModifier)

    def test_macos_window_flags_preserve_unrelated_bits_without_activating(self):
        appkit = SimpleNamespace(NSWindowCollectionBehaviorMoveToActiveSpace=2,
                                 NSWindowCollectionBehaviorFullScreenPrimary=128,
                                 NSWindowCollectionBehaviorFullScreenNone=512,
                                 NSWindowCollectionBehaviorCanJoinAllSpaces=1,
                                 NSWindowCollectionBehaviorFullScreenAuxiliary=256,
                                 NSWindowCollectionBehaviorIgnoresCycle=64,
                                 NSStatusWindowLevel=25)
        native = Mock()
        native.collectionBehavior.return_value = 2 | 128 | 512 | 4096
        native.level.return_value = 3
        desktop_pet._apply_macos_window_level(native, appkit)
        native.setCollectionBehavior_.assert_called_once_with(4096 | 1 | 256 | 64)
        native.setLevel_.assert_called_once_with(25)
        native.makeKeyAndOrderFront_.assert_not_called()
        native.orderFrontRegardless.assert_not_called()
        native.level.return_value = 30
        native.setLevel_.reset_mock()
        desktop_pet._apply_macos_window_level(native, appkit)
        native.setLevel_.assert_not_called()

    def test_cocoa_bridge_uses_view_pointer_and_does_not_activate(self):
        import ctypes
        native = Mock()
        native.collectionBehavior.return_value = 0
        native.level.return_value = 3
        view = Mock()
        view.window.return_value = native
        bridge = SimpleNamespace(objc_object=Mock(return_value=view))
        kit = SimpleNamespace(NSWindowCollectionBehaviorMoveToActiveSpace=2,
                              NSWindowCollectionBehaviorFullScreenPrimary=128,
                              NSWindowCollectionBehaviorFullScreenNone=512,
                              NSWindowCollectionBehaviorCanJoinAllSpaces=1,
                              NSWindowCollectionBehaviorFullScreenAuxiliary=256,
                              NSWindowCollectionBehaviorIgnoresCycle=64,
                              NSStatusWindowLevel=25)
        fake_window = Mock()
        fake_window.isVisible.return_value = True
        fake_window.winId.return_value = 1234
        with patch.object(desktop_pet.QApplication, "platformName", return_value="cocoa"), \
             patch.dict(sys.modules, {"AppKit": kit, "objc": bridge}):
            self.assertTrue(desktop_pet._configure_macos_floating(fake_window))
        pointer = bridge.objc_object.call_args.kwargs["c_void_p"]
        self.assertIsInstance(pointer, ctypes.c_void_p)
        self.assertEqual(pointer.value, 1234)
        native.setLevel_.assert_called_once_with(25)
        native.makeKeyAndOrderFront_.assert_not_called()
        native.orderFrontRegardless.assert_not_called()

    def test_cocoa_input_change_syncs_qwindow_and_preserves_native_floating_setup(self):
        native = Mock()
        view = Mock()
        view.window.return_value = native
        bridge = SimpleNamespace(objc_object=Mock(return_value=view))
        window = Mock()
        initial_flags = desktop_pet.FLOATING
        window.windowFlags.return_value = initial_flags
        window.winId.return_value = 1234
        handle = window.windowHandle.return_value
        state = {"flags": initial_flags, "level": 27, "behavior": 4417, "ignores": False}
        native.level.side_effect = lambda: state["level"]
        native.collectionBehavior.side_effect = lambda: state["behavior"]
        native.ignoresMouseEvents.side_effect = lambda: state["ignores"]
        native.setLevel_.side_effect = lambda value: state.update(level=value)
        native.setCollectionBehavior_.side_effect = lambda value: state.update(behavior=value)
        native.setIgnoresMouseEvents_.side_effect = lambda value: state.update(ignores=value)

        def platform_flags(flag, enabled):
            current = int(state["flags"])
            state["flags"] = Qt.WindowType(current | int(flag) if enabled else current & ~int(flag))
            # QCocoaWindow::setWindowFlags also reapplies its default level and
            # collection behavior; neither should leak into a hover update.
            state.update(level=8, behavior=128, ignores=enabled)

        handle.setFlag.side_effect = platform_flags
        with patch.object(desktop_pet.QApplication, "platformName", return_value="cocoa"), \
             patch.dict(sys.modules, {"objc": bridge}):
            for enabled in (True, False):
                desktop_pet._set_input_passthrough(window, enabled)
                self.assertEqual(bool(state["flags"] & Qt.WindowType.WindowTransparentForInput), enabled)
                self.assertEqual(int(window.overrideWindowFlags.call_args.args[0]) &
                                 ~int(Qt.WindowType.WindowTransparentForInput), int(initial_flags))
                self.assertEqual(state["ignores"], enabled)
                self.assertEqual((state["level"], state["behavior"]), (27, 4417))
                window.windowFlags.return_value = state["flags"]
        self.assertEqual(window.overrideWindowFlags.call_args_list, [
            unittest.mock.call(initial_flags | Qt.WindowType.WindowTransparentForInput),
            unittest.mock.call(initial_flags)])
        self.assertEqual(handle.setFlag.call_args_list, [
            unittest.mock.call(Qt.WindowType.WindowTransparentForInput, True),
            unittest.mock.call(Qt.WindowType.WindowTransparentForInput, False)])
        window.setWindowFlag.assert_not_called()
        window.show.assert_not_called()
        window.hide.assert_not_called()

    def test_floating_native_setup_is_event_driven_and_offscreen_safe(self):
        with patch.object(self.pet, "winId") as win_id:
            self.assertFalse(desktop_pet._configure_macos_floating(self.pet))
            win_id.assert_not_called()
        watcher = desktop_pet._FloatingEvents(self.pet)
        with patch.object(desktop_pet.QTimer, "singleShot") as schedule, \
             patch.object(desktop_pet, "_configure_macos_floating", return_value=False) as configure:
            watcher.eventFilter(self.pet, QEvent(QEvent.Type.Show))
            watcher.eventFilter(self.pet, QEvent(QEvent.Type.WinIdChange))
            watcher.eventFilter(self.pet, QEvent(QEvent.Type.Paint))
            schedule.assert_called_once()
            schedule.call_args.args[1]()
            configure.assert_called_once_with(self.pet)
            watcher.eventFilter(self.pet, QEvent(QEvent.Type.Paint))
            schedule.assert_called_once()

    def test_portal_native_restack_preserves_layer_order(self):
        calls = []
        def surface(name):
            obj = Mock()
            obj.isVisible.return_value = True
            obj.raise_.side_effect = lambda: calls.append(name)
            return obj
        back, front = surface("back"), surface("front")
        pet = surface("pet")
        pet.fx, pet.toolbar, pet.bubble = surface("fx"), surface("toolbar"), surface("bubble")
        layer = desktop_pet.PortalLayer(pet)
        layer.windows[1] = (back, front)
        layer._restack()
        self.assertEqual(calls, ["back", "pet", "fx", "front", "toolbar", "bubble"])
        pet.activateWindow.assert_not_called()

    def test_character_is_a_transparent_floating_window_with_a_click_through_effect_layer(self):
        pet = self.pet
        for window in (pet, pet.toolbar, pet.bubble, pet.fx):
            self.assertTrue(window.windowFlags() & Qt.WindowType.FramelessWindowHint)
            self.assertTrue(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow))
        self.assertTrue(pet.fx.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        self.assertFalse(pet.toolbar.isVisible())
        self.assertIsNone(pet.chat_bar)
        self.assertIsNone(pet.activity_card)
        self.client.send.assert_not_called()

    def _edge_pet(self, side, area, scale):
        pet = self.make()
        pet.set_scale(scale)
        b = pet.brain
        b.set_ground(area.left(), area.right() + 1, area.bottom() + 1, area.top())
        b.place(area.center().x())
        b._queue(Step("edge_peek", 30, edge_side=side), now=self.t[0], interrupt=True)
        b.place(b.left + b.figure * EDGE_PEEK if side == -1 else b.right - b.figure * EDGE_PEEK)
        pet._sync_windows(force=True)
        return pet

    def test_edge_mask_and_paint_stay_on_the_chosen_screen_even_during_retreat_and_fade(self):
        area = QRect(-1100, 30, 1100, 800)
        for side, scale in ((-1, 0.8), (1, 1.5)):
            with self.subTest(side=side, scale=scale):
                pet = self._edge_pet(side, area, scale)
                try:
                    for retreat in (False, True):
                        if retreat:
                            pet.brain._queue(Step("idle", 4), now=self.t[0], interrupt=True)
                            pet.brain._fade = ("idle", 0, False, self.t[0], 1.0)
                            pet._sync_windows(force=True)
                            self.assertEqual(pet.brain.clip, "walk")
                        self.assertFalse(pet.mask().isEmpty())
                        self.assertTrue(pet.mask().translated(pet.pos()).subtracted(QRegion(area)).isEmpty())
                        image = pet.grab().toImage()
                        visible = 0
                        for y in range(image.height()):
                            for x in range(image.width()):
                                alpha = image.pixelColor(x, y).alpha()
                                if area.contains(pet.pos() + QPoint(x, y)):
                                    visible += alpha > 0
                                else:
                                    self.assertEqual(alpha, 0)
                        self.assertGreater(visible, 100)
                finally:
                    pet.close()
                    pet.pool.waitForDone(1000)

    def test_drag_hidden_at_each_edge_stays_clickable_and_clipped(self):
        from PySide6.QtGui import QCursor
        area = QRect(0, 0, 800, 800)
        for edge, target in (("left", (-50, 400)), ("right", (850, 400)),
                             ("top", (400, -300)), ("bottom", (400, 1100))):
            with self.subTest(edge=edge):
                pet = self.make()
                try:
                    pet.show()
                    pet.animation.stop()
                    pet._ground_from = lambda x, y: None
                    brain = pet.brain
                    brain.set_ground(0, 800, 800, 0)
                    brain.place(400)
                    self.t[0] += .1
                    start = (brain.x, brain.y - 80)
                    pet.mousePressEvent(self.mouse(QEvent.Type.MouseButtonPress, start))
                    self.t[0] += .1
                    pet.mouseMoveEvent(self.mouse(QEvent.Type.MouseMove, (400, 500),
                                                 button=Qt.MouseButton.NoButton,
                                                 buttons=Qt.MouseButton.LeftButton))
                    pet.step()
                    self.t[0] += .1
                    pet.mouseMoveEvent(self.mouse(QEvent.Type.MouseMove, target,
                                                 button=Qt.MouseButton.NoButton,
                                                 buttons=Qt.MouseButton.LeftButton))
                    pet.step()
                    self.t[0] += .1
                    pet.mouseReleaseEvent(self.mouse(QEvent.Type.MouseButtonRelease, target,
                                                    buttons=Qt.MouseButton.NoButton))
                    self.advance(5, pet=pet)
                    self.assertEqual((brain.mode, brain.hidden_edge), ("hidden", edge))
                    pet._sync_windows(force=True)
                    self.assertFalse(pet.mask().isEmpty())
                    self.assertTrue(pet.mask().translated(pet.pos()).subtracted(QRegion(area)).isEmpty())
                    self.assertEqual(brain.top_peek, edge == "top")
                    img = pet.grab().toImage()
                    clickable = [QPoint(x, y) for y in range(0, img.height(), 2)
                                 for x in range(0, img.width(), 2)
                                 if pet.mask().contains(QPoint(x, y)) and img.pixelColor(x, y).alpha() > 30]
                    self.assertGreaterEqual(len(clickable), 100, "hidden figure has too little visible clickable area")
                    self.assertGreaterEqual(max(p.x() for p in clickable) - min(p.x() for p in clickable), 20)
                    self.assertGreaterEqual(max(p.y() for p in clickable) - min(p.y() for p in clickable), 20)
                    point = pet.pos() + clickable[len(clickable) // 2]
                    brain.hover(self.t[0], point.x(), point.y(), near=True)
                    self.advance(.2, pet=pet)
                    self.assertEqual((brain.mode, brain.hidden_edge), ("hidden", edge))
                    pos = (point.x(), point.y())
                    pet.mousePressEvent(self.mouse(QEvent.Type.MouseButtonPress, pos))
                    pet.mouseReleaseEvent(self.mouse(QEvent.Type.MouseButtonRelease, pos,
                                                    buttons=Qt.MouseButton.NoButton))
                    self.assertIsNone(brain.hidden_edge)
                finally:
                    pet.close()
                    pet.pool.waitForDone(1000)

    def _hidden_render_pose(self, edge, clip, scale, area):
        pet, brain = self.pet, self.pet.brain
        brain.scale = scale
        pet._apply_size()
        brain.set_ground(area.left(), area.right() + 1, area.bottom() + 1, area.top())
        brain.x, brain.y = area.center().x(), 450
        brain.mode, brain.hidden_edge = "hidden", edge
        brain.facing = -1 if edge == "right" else 1
        brain.top_peek, brain.bottom_peek = edge == "top", edge == "bottom"
        brain.hidden_asleep = brain._role(clip) == "edge_sleep"
        brain._hidden_side_y = 450
        brain._hidden_clip = clip
        brain._hidden_awake_clip = "boundary_top_look" if edge == "top" else "motion_edge_look"
        brain._set_clip(clip, self.t[0], restart=True)
        brain.x, brain.y = brain._hidden_target()
        brain._now = self.t[0]
        pet.show()
        pet._sync_windows(force=True)
        return pet, brain

    def _edge_source_ink(self, pet, rows=None):
        brain = pet.brain
        strip, frame, mirrored, _ = brain.pose()
        pixmap = self.sprites.pixmap(strip, frame, mirrored, brain.scale, 1.0)
        region = QRegion(pixmap.mask())
        if rows is not None:
            factor = self.sprites.points(brain.scale)
            top, bottom = (round(value * factor) for value in rows)
            region = region.intersected(QRegion(QRect(0, top, pixmap.width(), bottom - top)))
        anchor = pet.window_anchor()
        origin = pet.pos() + QPoint(round(anchor.x() - pet.anchor_pt[0]),
                                    round(anchor.y() - pet.anchor_pt[1]))
        return region.translated(origin)

    def test_top_hidden_pixels_show_a_head_band_and_keep_source_legs_outside(self):
        area = QRect(0, 33, 1440, 827)
        for scale in (.6, 1.0, 1.5):
            for clip in ("boundary_top_look", "boundary_top_sleep", "edge_daily_top_wonder"):
                pet, brain = self._hidden_render_pose("top", clip, scale, area)
                started = self.t[0]
                for index, elapsed in enumerate((0, .4, .8, 1.4, 3.4)):
                    with self.subTest(scale=scale, clip=clip, elapsed=elapsed):
                        brain._now = started + elapsed
                        brain._hidden_gaze = index % 3
                        brain._hidden_blink_started = brain._now if index == 3 else -10
                        pet._sync_windows(force=True)
                        ink = self._edge_source_ink(pet)
                        visible = ink.intersected(QRegion(area))
                        self.assertFalse(visible.isEmpty())
                        self.assertFalse(ink.subtracted(QRegion(area)).isEmpty())
                        painted = QRegion(pet.grab().mask()).translated(pet.pos())
                        self.assertTrue(painted.subtracted(QRegion(area)).isEmpty())
                        self.assertGreater(painted.boundingRect().height(), brain.figure * .25)
                        self.assertLess(painted.boundingRect().height(), brain.figure * .5)
                        # In these reviewed inverted sheets the upper source band
                        # contains shoes/legs, above the face at the bottom.
                        legs = self._edge_source_ink(pet, (0, 340))
                        self.assertFalse(legs.isEmpty())
                        self.assertTrue(legs.intersected(QRegion(area)).isEmpty())

    def test_side_sleep_pixels_keep_the_grabbed_pose_and_hide_lower_source_legs(self):
        area = QRect(0, 33, 1440, 827)
        for scale in (.6, 1.0, 1.5):
            for edge in ("left", "right"):
                pet, brain = self._hidden_render_pose(edge, "motion_edge_look", scale, area)
                awake_anchor = (brain.x, brain.y)
                brain._hidden_sleep_at = self.t[0]
                brain.tick(self.t[0])
                self.assertEqual(brain.clip, "boundary_side_doze")
                for elapsed in (0, .4, .8, 3.4, 120):
                    with self.subTest(scale=scale, edge=edge, elapsed=elapsed):
                        brain.tick(self.t[0] + elapsed)
                        pet._sync_windows(force=True)
                        self.assertEqual(brain.pose()[0], "motion_edge_look")
                        self.assertEqual((brain.x, brain.y), awake_anchor)
                        self.assertFalse(self._edge_source_ink(pet).intersected(QRegion(area)).isEmpty())
                        legs = self._edge_source_ink(pet, (440, 512))
                        self.assertFalse(legs.isEmpty())
                        self.assertTrue(legs.intersected(QRegion(area)).isEmpty())
                        if elapsed >= 3.4:
                            self.assertEqual(brain.pose()[1], 3)
                        self.assertIsNone(brain._hidden_slip_started)

    def test_top_exit_cast_keeps_the_body_hidden_until_the_portal_opens(self):
        area = QRect(0, 33, 1440, 827)
        for scale in (.6, 1.0, 1.5):
            with self.subTest(scale=scale):
                pet, brain = self._hidden_render_pose("top", "boundary_top_look", scale, area)
                brain.poke(self.t[0])
                anchor_y = brain.y
                frames = set()
                for elapsed in (0, .15, .35, .6, .9, 1.2):
                    brain.tick(self.t[0] + elapsed)
                    pet._sync_windows(force=True)
                    height = QRegion(pet.grab().mask()).boundingRect().height()
                    self.assertLess(height, brain.figure * .5)
                    self.assertGreater(height, brain.figure * .25)
                    self.assertAlmostEqual(brain.y, anchor_y)
                    self.assertEqual(brain.clip, "edge_daily_top_cast")
                    frames.add(brain.pose()[1])
                    if elapsed >= .9:
                        self.assertTrue(any(p.openness(self.t[0] + elapsed) > .5 for p in brain.portals))
                self.assertEqual(frames, {0, 1, 2, 3})
                for i in range(73, 481):
                    brain.tick(self.t[0] + i / 60)

    def test_new_edge_role_has_no_shadow_but_walking_keeps_it(self):
        area = QRect(-1100, 30, 1100, 800)
        pet = self._edge_pet(-1, area, 1.0)
        try:
            brain = pet.brain
            with patch.dict(desktop_pet.CLIPS, {"motion_edge_peek": ("edge_peek", [0], 1, True, "stand")}), \
                 patch.dict(brain.repertoire.actions, {"motion_edge_peek": {"role": "edge"}}):
                brain.step.clip = "motion_edge_peek"
                brain._set_clip("motion_edge_peek", self.t[0], restart=True)
                strip, frame, mirrored, transform = brain.pose()
                pet._update_mask(strip, frame, mirrored, transform)
                anchor = pet.window_anchor()
                origin = QPoint(round(anchor.x() - pet.anchor_pt[0]), round(anchor.y() - pet.anchor_pt[1]))
                expected = pet.sprites.region(strip, frame, mirrored, brain.scale).translated(origin)
                expected = expected.intersected(QRegion(desktop_pet._screen_clip(pet, brain)))
                self.assertEqual(pet.mask(), expected)
                self.assertTrue(desktop_pet._edge_peeking(brain))
                brain.clip = "walk"
                self.assertFalse(desktop_pet._edge_peeking(brain))
        finally:
            pet.close()
            pet.pool.waitForDone(1000)

    def test_edge_particles_are_clipped_in_their_own_window_coordinates(self):
        area = QRect(-1100, 30, 1100, 800)
        pet = self._edge_pet(-1, area, 1.0)
        try:
            pet.brain._emit("heart", self.t[0])
            pet.brain.particles[-1].x = -0.7        # wholly behind the selected screen edge
            image = pet.fx.grab().toImage()
            self.assertFalse(any(image.pixelColor(x, y).alpha()
                                 for y in range(image.height()) for x in range(image.width())))
        finally:
            pet.close()
            pet.pool.waitForDone(1000)

    def test_sleepy_reply_effect_stays_inside_each_ledge_and_respects_reduced_motion(self):
        pet, brain = self.pet, self.pet.brain
        area = QRect(0, 33, 1440, 827)
        brain.set_ground(area.left(), area.right() + 1, area.bottom() + 1, area.top())
        pet.show()
        poses = {None: "life_sleep_hug_tail", "left": "boundary_side_doze",
                 "right": "boundary_side_doze", "bottom": "boundary_bottom_pillow",
                 "top": "boundary_top_sleep"}
        with patch.object(brain, "sleepy_reply", return_value=("reply", 0.34)) as beat:
            for edge, clip in poses.items():
                with self.subTest(edge=edge):
                    brain.place(720)
                    brain.hidden_edge, brain.hidden_asleep = edge, bool(edge)
                    brain.facing = -1 if edge == "right" else 1
                    brain.top_peek, brain.bottom_peek = edge == "top", edge == "bottom"
                    brain._set_clip(clip, self.t[0], restart=True)
                    if edge:
                        brain.mode, brain._hidden_clip, brain._hidden_side_y = "hidden", clip, 450
                        brain.x, brain.y = brain._hidden_target()
                    beat.return_value = ("reply", 0.34)
                    pet._sync_windows(force=True)
                    frame = pet.fx.grab()
                    ink = QRegion(frame.mask()).boundingRect()
                    self.assertFalse(ink.isEmpty())
                    scale = frame.devicePixelRatio()
                    visible = QRectF(ink.x() / scale, ink.y() / scale, ink.width() / scale, ink.height() / scale)
                    self.assertTrue(area.contains(visible.translated(QPointF(pet.fx.pos())).toAlignedRect()))
                    for phase in ("stir", "settle"):
                        beat.return_value = (phase, 0.34)
                        pet._sync_windows(force=True)
                        self.assertTrue(QRegion(pet.fx.grab().mask()).isEmpty())
            beat.return_value = ("reply", 0.34)
            brain.motion = False
            pet._sync_windows(force=True)
            self.assertTrue(QRegion(pet.fx.grab().mask()).isEmpty())

    def test_she_drops_in_lands_and_keeps_animating(self):
        self.pet.show()
        self.assertEqual(self.pet.brain.mode, "air")
        self.advance(1.5)
        self.assertEqual(self.pet.brain.mode, "ground")
        floor = self.pet.brain.floor
        self.assertEqual(self.pet.brain.y, floor)
        from regular.pet_brain import Step
        # 长段坐姿可以持续几分钟；明确排一段走路，验证原生窗口跟着脚底锚移动。
        brain = self.pet.brain
        brain.place((brain.left + brain.right) / 2)
        brain._queue(Step("walk", target_x=brain.x + 100), now=self.t[0], interrupt=True)
        frames, positions = set(), set()
        for _ in range(90):
            self.advance(1 / 30)
            strip, frame, *_ = self.pet.brain.pose()
            frames.add((strip, frame))
            positions.add(self.pet.pos().x())
        self.assertGreater(len(frames), 3)
        self.assertGreater(len(positions), 3)
        anchor = self.pet.window_anchor()
        self.assertAlmostEqual(self.pet.pos().y() + anchor.y(), floor, delta=1)

    def test_dragging_moves_the_window_and_release_falls_back_to_the_floor(self):
        self.settle()
        pet = self.pet
        start = pet.pos()
        pet.mousePressEvent(self.mouse(QEvent.Type.MouseButtonPress, (pet.brain.x, pet.brain.y - 80)))
        for i in range(1, 12):
            self.t[0] += 1 / 60
            pet.mouseMoveEvent(self.mouse(QEvent.Type.MouseMove, (pet.brain.x + 15, 400 - i * 10),
                                          button=Qt.MouseButton.NoButton, buttons=Qt.MouseButton.LeftButton))
            pet.step()
        self.assertTrue(pet.brain.clip == "dangle" or pet.brain._role(pet.brain.clip) == "drag")
        self.assertNotEqual(pet.pos(), start)
        self.assertFalse(pet.mask().isEmpty())          # rotating art keeps its own silhouette
        self.assertFalse(pet.mask().contains(QPoint(10, 10)))
        self.assertFalse(pet.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        pet.mouseReleaseEvent(self.mouse(QEvent.Type.MouseButtonRelease, (pet.brain.x, 290),
                                         buttons=Qt.MouseButton.NoButton))
        self.assertEqual(pet.brain.mode, "air")
        self.advance(2, fps=60)
        self.assertEqual(pet.brain.mode, "ground")
        self.assertFalse(pet.mask().isEmpty())
        self.assertFalse(pet.mask().contains(QPoint(0, 0)))

    def test_press_keeps_character_size_click_reacts_and_double_click_stays_with_the_pet(self):
        self.settle()
        pet = self.pet
        where = (pet.brain.x, pet.brain.y - 80)
        pet.mousePressEvent(self.mouse(QEvent.Type.MouseButtonPress, where))
        self.advance(0.1)
        self.assertEqual(pet.brain.transform(self.t[0])["sx"], 1.0)
        self.assertEqual(pet.brain.transform(self.t[0])["sy"], 1.0)
        pet.mouseReleaseEvent(self.mouse(QEvent.Type.MouseButtonRelease, where, buttons=Qt.MouseButton.NoButton))
        self.assertIn(pet.brain.clip, TAP_POOL)                           # 点击立刻有小幅反应
        self.assertNotIn(pet.brain.clip, ("pout", "point"))               # 不再跺脚 / 指人
        self.assertLess(abs(pet.brain.transform(self.t[0] + 0.1)["dy"]), 1.0)  # 点击不弹跳
        self.advance(0.5)
        # Qt replaces the second press with MouseButtonDblClick.
        self.app.sendEvent(pet, self.mouse(QEvent.Type.MouseButtonDblClick, where))
        self.app.sendEvent(pet, self.mouse(QEvent.Type.MouseButtonRelease, where, buttons=Qt.MouseButton.NoButton))
        self.assertEqual(len(pet.brain.pokes), 2)
        self.assertIsNone(pet.chat_bar)                                    # 双击不再抢点击弹对话框
        pet.toolbar.chat.click()                                           # 聊天只走圆盘的「聊两句」
        self.assertTrue(pet.chat_bar.isVisible())

    def test_double_click_during_a_rally_never_opens_chat(self):
        self.settle()
        pet = self.pet
        pet.play()
        where = (pet.brain.x, pet.brain.y - 80)
        self.app.sendEvent(pet, self.mouse(QEvent.Type.MouseButtonPress, where))
        self.app.sendEvent(pet, self.mouse(QEvent.Type.MouseButtonRelease, where, buttons=Qt.MouseButton.NoButton))
        self.advance(.6)       # she raises her hand for the next round
        self.app.sendEvent(pet, self.mouse(QEvent.Type.MouseButtonDblClick, where))
        self.app.sendEvent(pet, self.mouse(QEvent.Type.MouseButtonRelease, where, buttons=Qt.MouseButton.NoButton))
        self.assertIsNone(pet.chat_bar)
        self.assertEqual(pet.brain.game_streak, 2)                       # 点击全归游戏
        self.assertEqual(len(pet.brain.pokes), 2)
        pet.toolbar.chat.click()
        self.assertTrue(pet.chat_bar.isVisible())
        self.assertFalse(pet.brain.game_active)                           # 聊天打开，本局取消但不算输
        self.assertEqual(pet.brain.game_best, 2)

    def test_four_fast_clicks_are_four_interactions_with_qt_double_click_events(self):
        self.settle()
        pet = self.pet
        where = (pet.brain.x, pet.brain.y - 80)
        for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                     QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self.app.sendEvent(pet, self.mouse(kind, where))
            self.t[0] += .05
            self.app.sendEvent(pet, self.mouse(QEvent.Type.MouseButtonRelease, where,
                                              buttons=Qt.MouseButton.NoButton))
        self.assertEqual(len(pet.brain.pokes), 4)
        self.assertIsNone(pet.chat_bar)

    def test_nearby_cursor_reveals_the_side_palette_and_leaving_hides_it_later(self):
        self.settle()
        pet = self.pet
        pet.show()
        near = QPoint(round(pet.brain.x), round(pet.brain.y - 60))
        with patch.object(desktop_pet.QCursor, "pos", return_value=near):
            self.advance(0.2)
        self.assertTrue(pet.toolbar.isVisible())
        self.assertTrue(pet.brain.attention)
        left, top, right, bottom = pet.brain.body_rect()
        self.assertFalse(QRect(round(left), round(top), round(right - left), round(bottom - top))
                         .intersects(pet.toolbar.geometry().adjusted(4, 4, -4, -4)))
        with patch.object(desktop_pet.QCursor, "pos", return_value=QPoint(-5000, -5000)):
            self.advance(0.3)
            self.assertTrue(pet.toolbar.isVisible())
            self.advance(0.8)
        self.assertFalse(pet.toolbar.isVisible())

    def test_the_shell_reports_only_how_long_keyboard_and_mouse_have_been_idle(self):
        pet = self.pet
        self.assertIsNone(pet.idle_probe())              # no system idle clock under the offscreen platform
        here = QPoint(40, 40)
        self.assertEqual(pet._owner_idle(here), 0.0)     # the cursor moved: someone is here
        pet._owner_wall -= 400                           # wall clock, so a lid closed overnight counts
        self.assertGreaterEqual(pet._owner_idle(here), 400)
        self.assertLess(pet._owner_idle(QPoint(41, 40)), 1)
        pet._owner_wall -= 400
        pet.idle_probe = lambda: 0.2                     # a key was pressed although the cursor is still
        self.assertLess(pet._owner_idle(QPoint(41, 40)), 1)
        pet._owner_wall -= 400
        pet.idle_probe = lambda: 50.0                    # nothing just now: the last seen input stands
        self.assertGreaterEqual(pet._owner_idle(QPoint(41, 40)), 400)

    def test_she_notices_the_owner_leaving_and_greets_the_return(self):
        self.settle()
        pet, brain = self.pet, self.pet.brain
        pet.show()
        near = QPoint(round(brain.x), round(brain.y - 60))
        with patch.object(desktop_pet.QCursor, "pos", return_value=near):
            self.advance(0.2)
            self.assertTrue(pet.toolbar.isVisible() and brain.attention and not brain.owner_away)
            pet._owner_wall -= OWNER_AWAY + 60           # the cursor is still parked on her, the owner is gone
            self.advance(1.0)
            self.assertTrue(brain.owner_away)
            self.assertFalse(pet.toolbar.isVisible() or brain.attention or brain.pointer.near)
        brain._queue(Step("idle", 60), now=self.t[0], interrupt=True)
        with patch.object(desktop_pet.QCursor, "pos", return_value=near + QPoint(3, 0)):
            self.advance(0.2)
        self.assertFalse(brain.owner_away)
        self.assertEqual(brain.clip, "peek")
        self.assertIn(pet.bubble.text, LINES["back"])
        self.assertTrue(pet.toolbar.isVisible())

    def test_reminders_have_a_switch_in_more_that_is_remembered(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data" / "desktop-pet.json"
            pet = self.make(path)
            self.assertTrue(pet.brain.reminders)
            pet.show()
            pet.show_menu()
            switch = next(b for b in pet._menu.findChildren(QPushButton) if b.text() == "久坐和深夜提醒：开")
            self.assertTrue(switch.isChecked())
            self.assertGreaterEqual(pet._menu.height(), pet._menu.layout().minimumSize().height())
            switch.click()
            self.assertFalse(pet.brain.reminders)
            self.assertIs(json.loads(path.read_text(encoding="utf-8"))["reminders"], False)
            pet.close()
            again = self.make(path)
            self.assertFalse(again.brain.reminders)
            again.show_menu()
            self.assertIn("久坐和深夜提醒：关", [b.text() for b in again._menu.findChildren(QPushButton)])
            again.close()
            # A file from before the switch keeps reminders on; a malformed value falls back to defaults.
            path.write_text(json.dumps({"scale": 1.2, "x": 600, "quiet": True, "motion": True}))
            old = self.make(path)
            self.assertEqual((old.brain.scale, old.brain.quiet, old.brain.reminders), (1.2, True, True))
            old.close()
            path.write_text(json.dumps({"scale": 1.2, "x": 600, "quiet": True, "motion": True, "reminders": "no"}))
            bad = self.make(path)
            self.assertEqual((bad.brain.scale, bad.brain.quiet, bad.brain.reminders), (1.0, False, True))
            bad.close()

    def test_chat_pill_never_covers_the_palette_and_activity_card_fits_its_entries(self):
        self.settle()
        pet = self.pet
        pet.show()
        near = QPoint(round(pet.brain.x), round(pet.brain.y - 60))
        with patch.object(desktop_pet.QCursor, "pos", return_value=near):
            self.advance(0.2)
            pet.show_chat()
            self.advance(0.2)
        self.assertTrue(pet.toolbar.isVisible())
        self.assertFalse(pet.chat_bar.geometry().intersects(pet.toolbar.geometry()))
        self.assertEqual(pet.toolTip(), "")          # status lives in the activity card, not over the palette
        pet.show_activity()
        empty = pet.activity_card.height()
        for i in range(8):
            pet._record(f"合成动态 {i}")
        self.assertGreater(pet.activity_card.height(), empty)
        self.assertLessEqual(pet.activity_card.height(), 420)

    def test_notifications_and_settings_dismiss_on_an_outside_click(self):
        self.settle()
        pet = self.pet
        pet.show()
        far = QPoint(4000, 3000)
        pet.show_activity()
        self.assertTrue(pet.activity_card.isVisible())
        pet.toolbar.hide()
        pet.dismiss_on_outside_click(far)
        self.assertFalse(pet.activity_card.isVisible())
        pet.show_menu()
        self.assertTrue(pet._menu.isVisible())
        pet.dismiss_on_outside_click(far)
        self.assertFalse(pet._menu.isVisible())

    def test_notifications_and_settings_are_mutually_exclusive_and_toggle(self):
        self.settle()
        pet = self.pet
        pet.show()
        pet.toolbar.show()
        pet._place_toolbar()
        pet.show_menu()
        self.assertTrue(pet._menu.isVisible())
        pet.show_activity()
        self.assertFalse(pet._menu.isVisible())
        self.assertTrue(pet.activity_card.isVisible())
        pet.show_menu()
        self.assertFalse(pet.activity_card.isVisible())
        self.assertTrue(pet._menu.isVisible())
        pet.show_menu()                                  # 再点一次「更多」就收起
        self.assertFalse(pet._menu.isVisible())
        pet.show_activity()
        self.assertTrue(pet.activity_card.isVisible())
        pet.show_activity()                              # 再点一次通知就收起
        self.assertFalse(pet.activity_card.isVisible())

    def test_ring_has_five_separate_buttons_and_changes_activity(self):
        self.settle()
        pet = self.pet
        buttons = (pet.toolbar.play, pet.toolbar.chat, pet.toolbar.voice,
                   pet.toolbar.activity, pet.toolbar.more)
        self.assertEqual(len({(b.x(), b.y()) for b in buttons}), 5)
        for i, first in enumerate(buttons):
            for second in buttons[i + 1:]:
                self.assertFalse(first.geometry().intersects(second.geometry()))
        pet.toolbar.play.click()
        self.assertFalse(pet.brain.game_active)
        chosen = [pet.brain.clip] + [step.clip for step in pet.brain.plan]
        self.assertTrue(any(clip != "idle" for clip in chosen))
        self.assertNotIn("highfive", chosen)
        self.assertNotIn(pet.brain.clip, ("pout", "point"))

    def test_a_gesture_never_makes_the_whole_figure_translucent(self):
        """交叉淡入曾经把整个人画成半透明，每换一帧就闪一下。"""
        self.settle()
        pet = self.pet
        pet.brain._queue(Step("pat"), now=self.t[0], interrupt=True)

        def opaque_ratio():
            img = pet.grab().toImage().convertToFormat(QImage.Format_ARGB32)
            solid = opaque = 0
            for y in range(0, img.height(), 4):
                for x in range(0, img.width(), 4):
                    alpha = (img.pixel(x, y) >> 24) & 255
                    if alpha > 8:
                        solid += 1
                        opaque += alpha > 245
            return opaque / max(1, solid)

        ratios = []
        for _ in range(24):
            self.t[0] += 1 / 30
            pet.step(self.t[0])
            self.app.processEvents()
            ratios.append(opaque_ratio())
        self.assertGreater(min(ratios), 0.6)

    def test_toolbar_actions_are_explicit(self):
        self.settle()
        pet = self.pet
        pet.toolbar.activity.click()
        self.assertTrue(pet.activity_card.isVisible())
        pet.toolbar.show()
        pet._place_toolbar()
        pet.toolbar.more.click()                                     # 更多: beside the ring, not at the pointer
        menu = pet._menu
        self.assertTrue(menu.isVisible())
        ring, panel = pet.toolbar.geometry(), menu.geometry()
        self.assertFalse(ring.intersects(panel))
        self.assertLess(abs(panel.center().y() - ring.center().y()), panel.height() // 2 + 1)
        feed = next(b for b in menu.findChildren(QPushButton) if b.text() == "投喂一块小饼干")
        feed.click()
        self.assertEqual(pet.brain.clip, "feed_expect")
        with patch.object(desktop_pet.webbrowser, "open") as browser:
            self.client.management_url.return_value = "http://127.0.0.1:8765/?token=x"
            next(b for b in menu.findChildren(QPushButton) if b.text() == "打开工作台").click()
        browser.assert_called_once_with("http://127.0.0.1:8765/?token=x")
        self.client.management_url.assert_called_once_with("/")   # the overview leads to setup while it is unfinished
        pet.toolbar.chat.click()
        self.assertTrue(pet.chat_bar.isVisible())
        self.client.send.assert_not_called()

    def test_a_manager_proposal_waits_for_a_click_before_any_switch_moves(self):
        from regular.desktop import Reply
        self.settle()
        self.ready()
        pet = self.pet
        reply = Reply("画图先关一下？你点个确认。")
        reply.action = {"kind": "toggle", "flag": "image", "label": "画图", "enabled": False}
        pet._finished("chat", {"ok": True, "value": reply})
        card = pet.proposal_card
        self.assertTrue(card.isVisible())
        self.assertIn("关掉「画图」", card.label.text())
        self.client.toggle.assert_not_called()
        card.no.click()                                   # 算了: nothing is sent
        self.app.processEvents()
        self.client.toggle.assert_not_called()
        pet._finished("chat", {"ok": True, "value": reply})
        self.client.toggle.return_value = "机器人在运行"
        pet.proposal_card.yes.click()
        for _ in range(100):
            self.app.processEvents()
            if "toggle" not in pet._jobs:
                break
            QTest.qWait(1)
        self.client.toggle.assert_called_once_with("image", False, CSRF)
        self.assertIn("已保存", pet.brain.bubble.text)
        self.assertIn("画图", pet.brain.bubble.text)
        self.assertIn("机器人在运行", pet.brain.bubble.text)
        handoff = Reply("这得改代码。")
        handoff.action = {"kind": "handoff"}
        pet._finished("chat", {"ok": True, "value": handoff})
        with patch.object(desktop_pet.webbrowser, "open"):
            pet.proposal_card.yes.click()
        self.client.management_url.assert_called_with("/iterate")

    def test_confirmation_keeps_her_in_place_and_has_real_transparent_corners(self):
        self.settle()
        from regular.pet_brain import Step
        self.pet.brain._queue(Step("walk", target_x=self.pet.brain.x + 150), now=self.t[0], interrupt=True)
        self.pet.propose({"kind": "toggle", "flag": "image", "label": "画图", "enabled": False})
        x = self.pet.brain.x
        self.advance(.5)
        self.assertEqual(self.pet.brain.x, x)
        self.assertTrue(self.pet._attention())
        shot = self.pet.proposal_card.grab().toImage()
        self.assertEqual(shot.pixelColor(0, 0).alpha(), 0)
        self.assertGreater(shot.pixelColor(shot.width() // 2, shot.height() // 2).alpha(), 0)
        self.pet.proposal_card.no.click()
        self.assertFalse(self.pet._attention())

    def test_a_pending_toggle_keeps_its_own_identity_and_next_confirmation_waits(self):
        self.settle()
        self.ready()
        first = {"kind": "toggle", "flag": "image", "label": "画图", "enabled": False}
        second = {"kind": "toggle", "flag": "voice_output", "label": "发语音", "enabled": True}
        with patch.object(self.pet, "_submit") as submit:
            self.pet.propose(first)
            self.pet.confirm_proposal(first)
            self.pet._jobs["toggle"] = object()  # the first authenticated request is still in flight
            self.pet.propose(second)
            self.pet.confirm_proposal(second)
            self.assertEqual(submit.call_count, 1)
            self.assertIs(self.pet._pending_toggle, first)
            self.assertTrue(self.pet.proposal_card.isVisible())
            self.assertFalse(self.pet.proposal_card.yes.isEnabled())
            self.pet._finished("toggle", {"ok": True, "value": "正在运行的机器人还不认这里的开关：更新并重启后才生效。"})
            self.assertIn("画图", self.pet.brain.bubble.text)
            self.assertIn("更新并重启后才生效", self.pet.brain.bubble.text)
            self.assertNotIn("画图关掉了", self.pet.brain.bubble.text)
            self.assertIsNone(self.pet._pending_toggle)
            self.assertTrue(self.pet.proposal_card.yes.isEnabled())
            self.pet.confirm_proposal(second)
            self.assertEqual(submit.call_count, 2)

    def test_dismissed_or_superseded_confirmation_cannot_execute_an_old_action(self):
        self.settle()
        self.ready()
        old = {"kind": "toggle", "flag": "image", "label": "画图", "enabled": False}
        new = {"kind": "handoff"}
        with patch.object(self.pet, "_submit") as submit:
            self.pet.propose(old)
            self.pet.proposal_card.no.click()
            self.pet.confirm_proposal(old)
            self.pet.propose(new)
            self.pet.confirm_proposal(old)
        submit.assert_not_called()
        self.client.toggle.assert_not_called()

    def test_pending_toggle_does_not_keep_the_qt_pool_alive_on_exit(self):
        self.settle()
        self.ready()
        entered, release = threading.Event(), threading.Event()
        def save(flag, enabled, csrf):
            entered.set()
            release.wait(2)
            return "已保存"
        self.client.toggle.side_effect = save
        action = {"kind": "toggle", "flag": "image", "label": "画图", "enabled": False}
        self.pet.propose(action)
        self.pet.proposal_card.yes.click()
        self.assertTrue(entered.wait(1))
        self.pet.close()
        self.assertTrue(self.pet.pool.waitForDone(10))
        release.set()
        for _ in range(100):
            self.app.processEvents()
            if "toggle" not in self.pet._jobs:
                break
            QTest.qWait(1)
        self.assertNotIn("toggle", self.pet._jobs)

    def test_failed_toggle_does_not_mark_a_separate_inflight_chat_as_finished(self):
        self.settle()
        self.ready()
        self.pet.chat_busy = True
        self.pet.brain.chat_sent(self.t[0])
        self.pet._pending_toggle = {"kind": "toggle", "flag": "image", "label": "画图", "enabled": False}
        self.pet._finished("toggle", {"ok": False, "message": "开关尚未保存，请稍后重试。"})
        self.assertTrue(self.pet.chat_busy)
        self.assertTrue(self.pet.brain.chat_pending)

    def test_replaced_confirmation_cards_and_exit_do_not_crash_qt_destruction(self):
        script = r'''
import gc
from unittest.mock import Mock
from PySide6.QtCore import QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from regular.desktop_pet import PetWidget
app = QApplication([])
client = Mock()
client.toggle.return_value = "已保存；下次启动使用。"
pet = PetWidget(client, quit_on_close=False)
for timer in (pet.animation, pet.poll, pet.presence_poll): timer.stop()
pet.available, pet.csrf = True, "synthetic-csrf-0123456789"
for n in range(18):
    pet.propose({"kind":"toggle", "flag":"image", "label":"画图", "enabled":False})
    if n % 3 == 0:
        pet.proposal_card.no.click()
    elif n % 3 == 1:
        pet.proposal_card.yes.click()
        for _ in range(100):
            app.processEvents()
            if "toggle" not in pet._jobs: break
            QTest.qWait(1)
        assert "toggle" not in pet._jobs
    else:
        pet.propose({"kind":"handoff"})
        pet.proposal_card.close()
    app.processEvents()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
pet.close()
pet.deleteLater()
app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
del pet
gc.collect()
print("confirmation ownership and exit passed")
'''
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        result = subprocess.run([sys.executable, "-c", script], env=env,
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("confirmation ownership and exit passed", result.stdout)

    def test_the_last_typed_characters_are_painted_too(self):
        """2026-11-06：投喂后的气泡停在「谢谢投」—— 补齐最后几个字的那一帧没有重绘。"""
        self.settle()
        pet = self.pet
        pet.brain.say("谢谢投喂～", now=self.t[0])
        with patch.object(pet.bubble, "update", side_effect=lambda: pet.bubble.grab()):   # paint only when asked
            for _ in range(12):
                self.t[0] += 1 / 30
                pet.step()
        self.assertEqual(pet.bubble.painted, "谢谢投喂～")
        self.assertFalse(pet.bubble.needs_paint(self.t[0]))

    def test_chat_is_single_flight_and_the_reply_comes_back_as_her_speech_bubble(self):
        self.settle()
        self.ready()
        pet = self.pet
        pet.show_chat()
        bar = pet.chat_bar
        bar.entry.setText("<img src='never-fetch-this'>合成文字")
        with patch.object(pet, "_submit") as submit:
            bar.send()
            bar.send()
        submit.assert_called_once()
        self.assertEqual(pet.brain.clip, "think")
        submit.call_args.args[1]()
        self.client.send.assert_called_once_with("<img src='never-fetch-this'>合成文字", CSRF)
        pet._finished("chat", {"ok": True, "value": "<script>这也是纯文本</script>"})
        pet.step()
        self.assertEqual(pet.brain.state_name, "reply")
        # A seated reply first finishes its short sit-down transition.
        for _ in range(30):
            if pet.brain.clip == pet.brain.state_clip:
                break
            self.t[0] += 0.05
            pet.step()
        self.assertEqual(pet.brain.clip, pet.brain.state_clip)
        self.assertTrue(pet.brain.clip in ("talk", "reply") or pet.brain._role(pet.brain.clip) == "reply")
        self.assertTrue(pet.bubble.isVisible())
        self.assertEqual(pet.bubble.text, "<script>这也是纯文本</script>")
        self.assertLessEqual(pet.bubble.geometry().bottom(), bar.geometry().bottom())
        bar.close()
        self.app.processEvents()
        self.assertFalse(pet._closing)
        self.assertFalse(self.app.quitOnLastWindowClosed())

    def test_presence_drives_her_and_is_logged_in_activity_once(self):
        self.settle()
        pet = self.pet
        payload = {"ok": True, "value": {"bot": "ready", "mood": 0.2, "events": [
            {"kind": "mention", "ts": 50.0}, {"kind": "said", "ts": 51.0},
            {"kind": "cue", "id": "c1", "ts": 52.0, "action": "cheer", "text": "测试全过了"}]}}
        pet._finished("presence", payload)
        pet._finished("presence", payload)
        texts = [text for _, text in pet.activity]
        self.assertEqual(texts, ["群里有人@了她", "她在群里回了一句", "Agent：测试全过了"])
        self.assertEqual(pet._presence_since, 51.0)
        self.assertEqual(pet.brain.clip, "cheer")
        self.assertEqual(pet._unread, 3)
        pet.show_activity()
        self.assertEqual(pet._unread, 0)
        pet._finished("presence", {"ok": False, "message": "old panel"})

    def test_preferences_restore_scale_position_and_modes_and_migrate_the_old_format(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data" / "desktop-pet.json"
            first = self.make(path)
            self.assertFalse(path.exists())
            first.brain.place(600)
            first.set_scale(1.2)
            first.set_quiet(True)
            first.set_motion(False)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved, {"scale": 1.2, "x": 600.0, "quiet": True, "motion": False, "reminders": True})
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            size = first.size()
            first.close()
            with patch("regular.desktop_pet.atomic_write_json") as write:
                second = self.make(path)
                write.assert_not_called()       # restoring is read-only
            self.assertEqual(second.brain.scale, 1.2)
            self.assertTrue(second.brain.quiet)
            self.assertFalse(second.brain.motion)
            self.assertEqual(second.brain.x, 600.0)
            self.assertEqual(second.size(), size)
            second.close()
            path.write_text(json.dumps({"scale": 0.85, "motion": True, "position": [640, 120]}))
            old = self.make(path)
            self.assertEqual((old.brain.scale, old.brain.x, old.brain.quiet), (0.85, 640.0, False))
            old.close()
            for text in ("not json", json.dumps({"scale": True, "x": 1, "quiet": False, "motion": True}),
                         json.dumps({"scale": 9, "x": 1, "quiet": False, "motion": True}),
                         json.dumps({"scale": 1, "x": float("nan"), "quiet": False, "motion": True})):
                path.write_text(text)
                pet = self.make(path)
                self.assertEqual(pet.brain.scale, 1.0)
                pet.close()

    def test_disabling_motion_stops_an_in_progress_walk_immediately(self):
        self.settle()
        from regular.pet_brain import Step
        self.pet.brain._queue(Step("walk", target_x=self.pet.brain.x + 200), now=self.t[0], interrupt=True)
        self.advance(.3)
        self.assertEqual(self.pet.brain.clip, "walk")
        self.pet.set_motion(False)
        stopped = self.pet.brain.x
        self.advance(1)
        self.assertEqual(self.pet.brain.x, stopped)
        self.assertNotEqual(self.pet.brain.clip, "walk")

    def test_bigger_size_scales_window_and_keeps_her_feet_on_the_floor(self):
        self.settle()
        pet = self.pet
        small = pet.size()
        pet.set_scale(1.5)
        self.assertGreater(pet.width(), small.width() * 1.4)
        self.assertAlmostEqual(pet.pos().y() + pet.window_anchor().y(), pet.brain.floor, delta=1)

    def test_bottom_peek_keeps_upper_screen_and_recovers_when_removed(self):
        upper = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 800, 800))
        lower = SimpleNamespace(availableGeometry=lambda: QRect(0, 800, 800, 800))
        brain = self.pet.brain
        brain.set_ground(0, 800, 800, 0)
        brain.bottom_peek = True
        brain.y = 840
        with patch.object(QApplication, "screens", return_value=[upper, lower]), \
             patch.object(brain, "tick"):
            self.pet.step()
            self.assertEqual(brain.floor, 800)
        brain.y = 840
        with patch.object(QApplication, "screens", return_value=[lower]), \
             patch.object(brain, "tick"):
            self.pet.step()
            self.assertEqual(brain.floor, 1600)
            self.assertGreaterEqual(brain.y, 800)

    def test_she_stays_on_a_remaining_screen_when_a_monitor_is_removed(self):
        primary = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 800, 800))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "desktop-pet.json"
            path.write_text(json.dumps({"scale": 1.0, "x": -1000, "quiet": False, "motion": False}))
            with patch.object(QApplication, "screens", return_value=[primary]), \
                 patch.object(QApplication, "primaryScreen", return_value=primary):
                pet = self.make(path)
                self.advance(0.5, pet=pet)
                self.assertTrue(0 < pet.brain.x < 800)
                self.assertEqual(pet.brain.floor, 800)
                pet.close()

    def test_status_worker_runs_off_gui_thread_without_duplicate_inflight_read(self):
        seen = []

        def session():
            seen.append(threading.get_ident())
            return {"csrf": CSRF, "available": True, "reason": "", "qq_connected": False}

        self.client.session.side_effect = session
        self.pet.refresh_connection()
        self.pet.refresh_connection()
        for _ in range(100):
            QTest.qWait(10)
            if not self.pet._jobs:
                break
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0], threading.get_ident())
        self.assertTrue(self.pet.available)
        self.client.send.assert_not_called()

    def test_pending_chat_does_not_keep_a_qt_pool_task_alive_during_exit(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def send(*args):
            entered.set()
            release.wait(3)
            return "后台仅完成这一次请求"

        self.ready()
        self.client.send.side_effect = send
        self.pet.send_chat("合成请求")
        self.assertTrue(entered.wait(1))
        self.assertEqual(self.pet.pool.activeThreadCount(), 0)
        self.pet.close()
        self.assertTrue(self.pet._closing)
        release.set()
        for _ in range(100):
            QTest.qWait(10)
            if "chat" not in self.pet._jobs:
                break
        self.client.send.assert_called_once()

    def test_native_signals_leave_qt_before_propagating_and_restore_handlers(self):
        originals = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
        for signum in originals:
            with self.subTest(signum=signum):
                app, pet = Mock(), Mock(_closing=False)

                def event_loop():
                    handler = signal.getsignal(signum)
                    handler(signum, None)  # simulate delivery, never signal a real process
                    app.exit.assert_called_once_with(0)
                    app.quit.assert_not_called()   # macOS quit() terminates before cleanup
                    return 0

                app.exec.side_effect = event_loop
                with patch.object(desktop_pet.QApplication, "instance", return_value=app), \
                     patch.object(desktop_pet, "PetWidget", return_value=pet), \
                     patch.object(desktop_pet.QTimer, "singleShot"):
                    with self.assertRaises(KeyboardInterrupt):
                        desktop_pet.run(port=8765, token="synthetic-no-network-token")
                pet.close.assert_called_once_with()
                for saved, handler in originals.items():
                    self.assertIs(signal.getsignal(saved), handler)


if __name__ == "__main__":
    unittest.main()
