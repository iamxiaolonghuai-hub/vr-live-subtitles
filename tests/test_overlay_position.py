import unittest
from unittest.mock import Mock

import openvr

from overlay import CaptionPosition, HeadsetTrackingUnavailable, SteamOverlay


def write_pose(poses, rows):
    pose = poses[openvr.k_unTrackedDeviceIndex_Hmd]
    pose.bPoseIsValid = True
    pose.bDeviceIsConnected = True
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            pose.mDeviceToAbsoluteTracking.m[row][column] = value


class OverlayPositionTests(unittest.TestCase):
    def setUp(self):
        self.overlay = SteamOverlay()
        self.overlay.handle = 42
        self.overlay.api = Mock()
        self.overlay.system = Mock()

    def assert_translation(self, matrix, expected):
        for row, value in enumerate(expected):
            self.assertAlmostEqual(matrix.m[row][3], value, places=5)

    def test_fixed_pose_keeps_its_reference_until_recentered(self):
        def sample_pose(origin, prediction, poses):
            self.assertEqual(origin, openvr.TrackingUniverseStanding)
            self.assertEqual(prediction, 0)
            if self.overlay.system.getDeviceToAbsoluteTrackingPose.call_count == 1:
                write_pose(poses, [(0, 0, 1, 3), (0, 1, 0, 1.6), (-1, 0, 0, 4)])
            else:
                write_pose(poses, [(1, 0, 0, 5), (0, 1, 0, 2), (0, 0, 1, 6)])

        self.overlay.system.getDeviceToAbsoluteTrackingPose.side_effect = sample_pose
        position = CaptionPosition(0.2, -0.4, 1.5)
        self.overlay.position(position, fixed=True)
        handle, origin, matrix = self.overlay.api.setOverlayTransformAbsolute.call_args.args
        self.assertEqual(handle, 42)
        self.assertEqual(origin, openvr.TrackingUniverseStanding)
        self.assert_translation(matrix, (1.5, 1.2, 3.8))
        self.assertAlmostEqual(matrix.m[2][0], -1)

        self.overlay.position(CaptionPosition(0.6, -0.4, 1.5), fixed=True)
        self.assert_translation(self.overlay.api.setOverlayTransformAbsolute.call_args.args[-1], (1.5, 1.2, 3.4))
        self.overlay.system.getDeviceToAbsoluteTrackingPose.assert_called_once()

        self.overlay.position(position, fixed=True, recenter=True)
        self.assert_translation(self.overlay.api.setOverlayTransformAbsolute.call_args.args[-1], (5.2, 1.6, 4.5))
        self.assertEqual(self.overlay.system.getDeviceToAbsoluteTrackingPose.call_count, 2)

        self.overlay.position(position, fixed=False)
        _, device, relative = self.overlay.api.setOverlayTransformTrackedDeviceRelative.call_args.args
        self.assertEqual(device, openvr.k_unTrackedDeviceIndex_Hmd)
        self.assert_translation(relative, (0.2, -0.4, -1.5))
        self.assertIsNone(self.overlay.space_anchor)

    def test_fixed_pose_can_retry_when_tracking_becomes_available(self):
        with self.assertRaises(HeadsetTrackingUnavailable):
            self.overlay.position(CaptionPosition(), fixed=True)
        self.overlay.api.setOverlayTransformAbsolute.assert_not_called()
        self.assertIsNone(self.overlay.space_anchor)

        self.overlay.system.getDeviceToAbsoluteTrackingPose.side_effect = (
            lambda _origin, _prediction, poses: write_pose(poses, [(1, 0, 0, 0), (0, 1, 0, 1), (0, 0, 1, 0)])
        )
        self.overlay.position(CaptionPosition(), fixed=True)
        self.assert_translation(self.overlay.api.setOverlayTransformAbsolute.call_args.args[-1], (0, 0.65, -1.55))

        current_anchor = self.overlay.space_anchor
        self.overlay.system.getDeviceToAbsoluteTrackingPose.side_effect = None
        with self.assertRaises(HeadsetTrackingUnavailable):
            self.overlay.position(CaptionPosition(), fixed=True, recenter=True)
        self.assertIs(self.overlay.space_anchor, current_anchor)
