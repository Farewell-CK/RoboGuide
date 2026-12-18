package com.seaway.guideassistant.fragment

import android.Manifest
import com.seaway.guideassistant.naviindoor.OutdoorShopActivity
import com.seaway.guideassistant.naviindoor.core.OutdoorShopTarget
import android.location.Location
import android.graphics.Bitmap
import android.net.Uri
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.content.Intent
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.InputType
import android.util.Log
import android.view.View
import android.view.SurfaceView
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.doOnLayout
import androidx.core.widget.doOnTextChanged
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.elabrador.mobilenavigation.NavigationRecording
import com.elabrador.mobilenavigation.archive.NavigationArchive
import com.seaway.guideassistant.archive.NavigationRecordsActivity
import com.seaway.guideassistant.navindoor.NaviIndoorActivity
import com.seaway.guideassistant.navindoor.NaviEntryPolicy
import com.elabrador.mobilenavigation.GuidanceLevel
import com.elabrador.mobilenavigation.LocalPlanSnapshot
import com.elabrador.mobilenavigation.GlassesCamera
import com.elabrador.mobilenavigation.GlassesNavigationFrame
import com.elabrador.mobilenavigation.GlassesPose
import com.elabrador.mobilenavigation.MonocularDepth
import com.elabrador.mobilenavigation.OutdoorNavController
import com.elabrador.mobilenavigation.PlaceSuggestion
import com.elabrador.mobilenavigation.PhoneSemanticState
import com.elabrador.mobilenavigation.VisionHintSettings
import com.seaway.guideassistant.BuildConfig
import com.seaway.guideassistant.R
import com.seaway.guideassistant.base.BaseBindFragment
import com.seaway.guideassistant.base.Constant
import com.seaway.guideassistant.ble.GlassesManager
import com.seaway.guideassistant.databinding.FragmentNavigateBinding
import com.seaway.guideassistant.depth.GlassesDepthProjection
import com.seaway.guideassistant.depth.GlassesDepthSampler
import com.seaway.guideassistant.depth.PhoneNavigationCamera
import com.seaway.guideassistant.navigation.NavigationPlanManager
import com.seaway.guideassistant.robot.RobotConnectionManager
import com.seaway.guideassistant.robot.RobotConversationLog
import com.seaway.guideassistant.utils.announceA11y
import com.seaway.guideassistant.voice.VoiceErrorReason
import com.seaway.guideassistant.voice.VoiceInputController
import com.seaway.guideassistant.ws.DeviceType
import com.seaway.guideassistant.ws.DeviceWatchClient
import com.seaway.smallutils.ToastUtil
import com.seaway.smallutils.TtsUtils
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import java.io.File
import java.util.Locale
import org.koin.android.ext.android.get
import org.koin.core.qualifier.named
import org.videolan.libvlc.LibVLC
import org.videolan.libvlc.Media
import org.videolan.libvlc.MediaPlayer as VlcMediaPlayer

class NavigateFragment : BaseBindFragment<FragmentNavigateBinding>() {

    companion object {
        private const val TAG_GLASSES_FEED = "NavGlassesFeed"
        private const val STATE_USE_D455F = "use_d455f"
        private const val GLASSES_MAPPING_DURATION_MS = 18_000L
        private const val GLASSES_RTSP_HANDSHAKE_TIMEOUT_MS = 4_500
        private const val GLASSES_FIRST_FRAME_TIMEOUT_MS = 9_000L
        private const val GLASSES_FROZEN_FRAME_TIMEOUT_MS = 4_000L
        private const val GLASSES_RECONNECT_DELAY_MS = 1_000L
        private const val GLASSES_BLUETOOTH_RETRY_MS = 20_000L
    }

    private var outdoorController: OutdoorNavController? = null
    private var voiceController: VoiceInputController? = null
    private var lastDispatchedPhaseIndex = -1
    private var lastDispatchedPlanId = -1
    private var lastAnnouncedCompleted = false
    private var lastSpokenGuidance: String? = null
    private var singleNavigationArchiveSession: String? = null
    private var latestPhoneLocation: Location? = null
    private var selectedArchiveDestination: PlaceSuggestion? = null
    private var routeRequestPending = false
    private var visualTargetKey: String? = null
    private var pendingVisualTarget: OutdoorShopTarget? = null
    private val shopResult = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val expected = visualTargetKey
        visualTargetKey = null
        if (result.resultCode == android.app.Activity.RESULT_OK && expected != null &&
            result.data?.getStringExtra(OutdoorShopActivity.RESULT_TARGET_KEY) == expected) {
            bind.tvNavStatus.text = "已确认目标店铺入口"
            bind.tvNavStatus.visibility = View.VISIBLE
            NavigationArchive.event("shop.entrance_confirmed", NavigationArchive.json("target_key", expected))
            outdoorController?.resetForRestart()
            finishSingleNavigationArchive("shop_entrance_confirmed")
            finishOutdoorPhase()
        } else {
            bind.tvNavStatus.text = "视觉导航已返回，可继续核对目标入口"
            bind.tvNavStatus.visibility = View.VISIBLE
        }
    }

    private fun PlaceSuggestion.shopTarget() = OutdoorShopTarget(name, address, latitude, longitude)

    private fun openShop(target: OutdoorShopTarget, collect: Boolean) {
        if (NavigationPlanManager.state.value is NavigationPlanManager.PlanState.InProgress) {
            Toast.makeText(requireContext(), "请先结束当前分阶段导航", Toast.LENGTH_LONG).show()
            return
        }
        if (!collect && (outdoorNavigationActive.value || routeRequestPending) &&
            selectedArchiveDestination?.let { runCatching { it.shopTarget() }.getOrNull() } != target) {
            Toast.makeText(requireContext(), "请先结束当前导航，再切换其他店铺", Toast.LENGTH_LONG).show()
            return
        }
        if (collect && (outdoorNavigationActive.value || routeRequestPending ||
                NavigationPlanManager.state.value is NavigationPlanManager.PlanState.InProgress)) {
            Toast.makeText(requireContext(), "请先结束当前导航再录制路线", Toast.LENGTH_LONG).show()
            return
        }
        val prefs = com.seaway.guideassistant.naviindoor.data.NaviPreferences(requireContext())
        visualTargetKey = if (!collect) prefs.session?.userId?.let {
            target.storageKey(it, prefs.connection.database)
        } else null
        voiceController?.release()
        TtsUtils.stop()
        stopPhoneCamera()
        stopGlassesPlayback()
        shopResult.launch(OutdoorShopActivity.intent(requireContext(), target, collect))
    }

    private fun handOffToShop(): Boolean {
        val target = selectedArchiveDestination?.let { runCatching { it.shopTarget() }.getOrNull() } ?: return false
        if (!OutdoorShopActivity.hasRoute(requireContext(), target)) return false
        if (NavigationPlanManager.state.value is NavigationPlanManager.PlanState.InProgress) return false
        pendingVisualTarget = target
        // Avoid interpreting this transition as completing a multi-stage navigation plan.
        outdoorController?.resetForRestart()
        outdoorNavigationActive.value = false
        routeRequestPending = false
        NavigationArchive.event("shop.visual_handoff", NavigationArchive.json("name", target.name))
        if (isResumed) {
            pendingVisualTarget = null
            openShop(target, false)
        }
        return true
    }

    private fun finishSingleNavigationArchive(reason: String) {
        val id = singleNavigationArchiveSession
        if (id != null && id == NavigationArchive.activeSessionId() && !NavigationPlanManager.archiveTaskActive()) {
            NavigationArchive.finish(reason)
        }
        singleNavigationArchiveSession = null
        routeRequestPending = false
        updateArchiveStatus()
    }

    private fun updateArchiveStatus() {
        bind.btnNavigationRecords.text = if (NavigationArchive.activeSessionId() != null) {
            "导航数据记录（正在记录）"
        } else {
            "导航数据记录"
        }
        bind.btnPlanRoute.text = if (routeRequestPending) "取消导航" else getString(R.string.nav_btn_start_outdoor)
    }

    /** Start before route planning so the request, validation failures and initialization are inside the session. */
    private fun beginOutdoorNavigationRequest(source: String) {
        if (NavigationPlanManager.state.value is NavigationPlanManager.PlanState.InProgress) {
            NavigationPlanManager.beginRecordingIfNeeded()
        } else if (NavigationArchive.activeSessionId() == null) {
            singleNavigationArchiveSession = NavigationArchive.begin("outdoor_navigation", NavigationRecording.startMetadata())
        } else if (!NavigationPlanManager.archiveTaskActive()) {
            singleNavigationArchiveSession = NavigationArchive.activeSessionId()
        }
        NavigationRecording.selectCamera(outdoorCameraSource())
        routeRequestPending = true
        NavigationArchive.event("navigation.requested", NavigationArchive.json(
            "source", source, "mode", "outdoor", "camera_source", outdoorCameraSource(),
            "start_input", bind.etStart.text.toString(),
            "start_mode", "current_phone_location", "destination_input", bind.etEnd.text.toString(),
            "start_location", archiveStartLocation(),
            "selected_destination", selectedArchiveDestination?.let {
                NavigationArchive.json("name", it.name, "address", it.address,
                    "latitude", it.latitude, "longitude", it.longitude, "coordinate_system", "GCJ02",
                    "source", "amap_place_suggestion")
            }
        ))
        NavigationArchive.event("user.action", NavigationArchive.json("action", "start_navigation", "source", source))
        updateArchiveStatus()
    }

    private fun archiveStartLocation(): org.json.JSONObject {
        val location = latestPhoneLocation ?: return NavigationArchive.json(
            "available", false, "reason", "no_phone_fix_at_start_request", "coordinate_system", "WGS84")
        val age = if (location.elapsedRealtimeNanos > 0) {
            (SystemClock.elapsedRealtimeNanos() - location.elapsedRealtimeNanos) / 1_000_000L
        } else null
        return NavigationArchive.json(
            "available", true, "source", "android_location", "coordinate_system", "WGS84",
            "latitude", location.latitude, "longitude", location.longitude,
            "accuracy_m", if (location.hasAccuracy()) location.accuracy else null,
            "provider", location.provider, "fix_unix_ms", location.time,
            "fix_elapsed_ns", location.elapsedRealtimeNanos, "age_at_request_ms", age,
            "valid_coordinates", location.latitude.isFinite() && location.longitude.isFinite() &&
                location.latitude in -90.0..90.0 && location.longitude in -180.0..180.0)
    }

    /** True once the outdoor route has started. */
    private val outdoorNavigationActive = MutableStateFlow(false)

    /** true：当前展示室内阶段 UI（groupIndoorMode 可见）。室外导航不依赖 NavigationPlanManager 的计划
     * 状态——用户可以不经过 Agent 下发计划、直接在本页手动"开始导航"，这种场景下 PlanState 一直是
     * Idle，若拿它做直播开关的前置条件，眼镜直播永远不会被打开。室内阶段本身就是计划驱动的，这里仍然
     * 用 renderPlanState 已经算出来的 showIndoor 同步即可。 */
    private val indoorPhaseActive = MutableStateFlow(false)
    private val useD455f = MutableStateFlow(false)
    private val outdoorPreviewActive = MutableStateFlow(false)
    private var libVLC: LibVLC? = null
    private var glassesPlayer: VlcMediaPlayer? = null
    private var glassesStreamOn = false
    private var wantGlassesRender = false
    private var glassesWifiPermissionRequested = false
    private var glassesPlaybackUrl: String? = null
    private var glassesStreamStartedAt = 0L
    private var glassesPlaybackStartedAt = 0L
    private var glassesFirstFrame = false
    private var lastSampledGlassesPicture = 0
    private var lastGlassesPicture = 0
    private var lastGlassesPictureAt = 0L
    private var glassesWifiRestarts = 0
    private var calibrationRecording: File? = null
    private var finishingCalibrationRecording = false
    private val calibrationDirectory: File
        get() = File(requireContext().filesDir, "glasses-calibration-video")
    private val glassesRetryHandler = Handler(Looper.getMainLooper())
    private var glassesRetryCount = 0
    private val maxGlassesRetries = 3
    private val glassesFirstFrameTimeout = Runnable {
        val url = glassesPlaybackUrl ?: return@Runnable
        checkGlassesFirstFrame()
        if (!glassesFirstFrame) {
            Log.w(TAG_GLASSES_FEED, "first_frame_timeout")
            retryGlassesPlayback(url)
        }
    }

    private var glassesDepth: GlassesDepthSampler? = null
    private var phoneCamera: PhoneNavigationCamera? = null
    private var phoneTrackingActive = false
    private var lastPhonePoseAt = 0L
    private var lastPhonePoseReceivedAt = -1L
    private var lastPhoneStatusAt = 0L
    private var lastPhoneFrameAt = -1L
    private var phoneCameraFailed = false
    private var phonePreviewPixels: IntArray? = null
    private val drawPhonePreview = Runnable {
        val pixels = phonePreviewPixels ?: return@Runnable
        phonePreviewPixels = null
        if (phoneCamera != null && !useD455f.value && !indoorPhaseActive.value) {
            bind.ivColorPreview.setImageBitmap(Bitmap.createBitmap(
                pixels, MonocularDepth.WIDTH, MonocularDepth.HEIGHT, Bitmap.Config.ARGB_8888))
        }
    }
    private var phoneStartupSince = -1L
    private var phoneStartupMessage = 0
    private var phoneStartupSpokeMovement = false
    private var phoneStartupMapReady = false
    private var phoneStartupAligning = false
    private val glassesDepthHandler = Handler(Looper.getMainLooper())
    private val phoneStartupTick = object : Runnable {
        override fun run() {
            refreshPhoneStartup()
            if (isResumed) glassesDepthHandler.postDelayed(this, 300L)
        }
    }
    private val glassesBluetoothRetry = Runnable {
        if (isResumed && wantGlassesRender &&
            GlassesManager.connectionState.value is GlassesManager.ConnectionState.Failed) {
            activity?.let { GlassesManager.requestPermissionsAndScan(it, requestPermission = false) }
        }
    }
    private var glassesDepthFocal = Float.NaN
    private var lastGlassesDepthAt = 0L
    private var lastGlassesProjectionAt = -1L
    private var latestGlassesDepthProjected = false
    private var glassesProjectionState = GlassesDepthProjection.PreviewState.WAITING
    private var glassesDepthFailed = false
    private var depthFailureDetails: String? = null
    private var mappingCaptureActive = false
    private val finishMappingCapture = Runnable {
        mappingCaptureActive = false
        bind.btnGlassesMappingCapture.setText(R.string.nav_glasses_mapping_capture)
        bind.btnGlassesMappingCapture.isEnabled = lastGlassesDepthAt > 0 && glassesDepthFocal.isFinite()
    }
    private val glassDepthTick = object : Runnable {
        override fun run() {
            if (!isResumed || useD455f.value || indoorPhaseActive.value) return
            checkGlassesFirstFrame()
            if (lastGlassesProjectionAt >= 0) updateGlassesProjectionState(SystemClock.elapsedRealtime())
            if (lastGlassesDepthAt > 0 && SystemClock.elapsedRealtime() - lastGlassesDepthAt > 5000L) {
                resetGlassesDepth(R.string.nav_glasses_depth_stale)
            }
            val player = glassesPlayer
            if (glassesFirstFrame && player != null) {
                val now = SystemClock.elapsedRealtime()
                val picture = displayedGlassesPictures(player)
                if (picture != lastGlassesPicture) {
                    lastGlassesPicture = picture
                    lastGlassesPictureAt = now
                } else if (now - lastGlassesPictureAt >= GLASSES_FROZEN_FRAME_TIMEOUT_MS) {
                    glassesPlaybackUrl?.let(::retryGlassesPlayback)
                }
                if (player === glassesPlayer && !glassesDepthFailed && player.isPlaying) {
                    sampleGlassesDepth(player, picture)
                }
            }
            glassesDepthHandler.postDelayed(this, 100L)
        }
    }

    private data class GlassesFeedDecision(
        val streamOn: Boolean,
        val keepWifiConnected: Boolean,
        val render: Boolean,
        val status: Int
    )

    private val permissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { grants ->
            if (grants[Manifest.permission.CAMERA] == true) {
                outdoorController?.onCameraPermissionGranted()
                updatePhoneCamera()
            } else if (Manifest.permission.CAMERA in grants && !useD455f.value) {
                bind.tvCameraStatus.setText(R.string.nav_phone_camera_permission)
            }
            if (grants[Manifest.permission.ACCESS_FINE_LOCATION] == true ||
                grants[Manifest.permission.ACCESS_COARSE_LOCATION] == true
            ) {
                outdoorController?.onLocationPermissionGranted()
            }
            if (Manifest.permission.NEARBY_WIFI_DEVICES in grants) {
                if (grants[Manifest.permission.NEARBY_WIFI_DEVICES] == true && glassesStreamOn) {
                    GlassesManager.startLiveStream()
                } else if (grants[Manifest.permission.NEARBY_WIFI_DEVICES] == false) {
                    renderGlassesStatus(R.string.nav_glasses_permission)
                }
            }
        }

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        savedInstanceState?.let { useD455f.value = it.getBoolean(STATE_USE_D455F) }
        outdoorController = OutdoorNavController(requireContext(), amapWebKey(), OutdoorListener())
        bind.btnAmapSettings.setOnClickListener { showAmapSettings() }
        renderOutdoorCameraSelection()
        bind.btnSwitchOutdoorCamera.setOnClickListener { switchOutdoorCamera() }
        bind.tvCameraStatus.setOnClickListener {
            if (!useD455f.value && phoneCamera == null) {
                ensureOutdoorPermissions()
                updatePhoneCamera()
            }
        }
        glassesDepthFocal = requireContext().getSharedPreferences("glasses-calibration", 0)
            .getFloat("fx_1632", GlassesCamera.FOCAL_PX)
        bind.btnGlassesFocalLength.setOnClickListener { configureGlassesFocalLength() }
        bind.switchGlassesObstaclePreview.visibility = if (BuildConfig.DEBUG && !useD455f.value) View.VISIBLE else View.GONE
        bind.switchGlassesObstaclePreview.setOnCheckedChangeListener { _, enabled ->
            outdoorController?.setGlassesObstaclePreviewEnabled(enabled && !useD455f.value && !indoorPhaseActive.value)
        }
        renderGlassesSingleFramePreview()
        bind.switchGlassesLocalPreview.setOnCheckedChangeListener { _, _ ->
            renderGlassesSingleFramePreview()
            clearGlassesProjection()
        }
        bind.btnGlassesMappingCapture.visibility = View.GONE
        bind.btnGlassesMappingCapture.setOnClickListener {
            val sampler = glassesDepth ?: return@setOnClickListener
            try {
                sampler.startMappingCapture(GLASSES_MAPPING_DURATION_MS)
                mappingCaptureActive = true
                bind.btnGlassesMappingCapture.setText(R.string.nav_glasses_mapping_capturing)
                bind.btnGlassesMappingCapture.isEnabled = false
                glassesDepthHandler.postDelayed(finishMappingCapture, GLASSES_MAPPING_DURATION_MS)
            } catch (error: IllegalStateException) {
                Log.w(TAG_GLASSES_FEED, "Unable to start mapping capture", error)
                Toast.makeText(requireContext(), R.string.nav_glasses_mapping_capture_failed, Toast.LENGTH_SHORT).show()
            }
        }
        bind.btnGlassesCalibrationRecord.setOnClickListener { toggleCalibrationRecording() }
        bind.btnGlassesCalibrationShare.setOnClickListener { shareCalibrationRecording() }
        updateCalibrationRecordingButtons()
        glassesDepth = GlassesDepthSampler(requireContext(), object : GlassesDepthSampler.Listener {
            override fun onObstacleDepth(capturedAt: Long, sectors: FloatArray?, imuTurn: Float,
                                         cameraToInertial: FloatArray?) {
                outdoorController?.onGlassesObstacleDepth(capturedAt, sectors, imuTurn, cameraToInertial)
            }

            override fun onDepth(result: MonocularDepth.Result, frame: Long, elapsedMs: Long,
                                 projection: Array<IntArray>?, navigationFrame: GlassesNavigationFrame) {
                val capturedAt = navigationFrame.capturedAt
                lastGlassesDepthAt = capturedAt
                if (bind.glassesLocalPreviewGroup.visibility == View.VISIBLE) {
                    val now = SystemClock.elapsedRealtime()
                    val fresh = now - capturedAt in 0 until GlassesDepthProjection.MAX_AGE_MS
                    latestGlassesDepthProjected = fresh && projection != null
                    if (fresh && projection != null) {
                        bind.glassesLocalPreview.setPlan(projection, null)
                        lastGlassesProjectionAt = capturedAt
                    }
                    updateGlassesProjectionState(now)
                }
                bind.btnGlassesMappingCapture.isEnabled = !mappingCaptureActive && result.sectorsMeters != null
                bind.ivGlassesDepth.setImageBitmap(result.preview)
                bind.ivGlassesDepth.visibility = View.VISIBLE
                val depthStatus = if (outdoorCameraSource() == "phone") R.string.nav_phone_depth_result
                    else R.string.nav_glasses_depth_result
                bind.tvGlassesDepthStatus.text = getString(depthStatus, frame, elapsedMs)
                bind.tvGlassesDistances.text = result.sectorsMeters?.let { meters ->
                    val values = meters.map { value ->
                        if (value.isFinite()) String.format(Locale.CHINA, "%.2f m", value) else "—"
                    }
                    getString(R.string.nav_glasses_depth_distances, values[0], values[1], values[2])
                } ?: getString(R.string.nav_glasses_depth_unscaled)
                val distances = result.sectorsMeters?.joinToString(",") ?: "unavailable"
                Log.i("PhoneDepth", "frame=$frame elapsed_ms=$elapsedMs sectors_m=$distances " +
                    "sample_elapsed_ms=$capturedAt fx_px=${navigationFrame.focalPx}")
                val meters = result.sectorsMeters
                outdoorController?.onGlassesDepth(navigationFrame)
                if (navigationFrame.recordingSegment != null) {
                    NavigationRecording.cameraEvent(navigationFrame.recordingSegment, "distance_summary", NavigationArchive.json(
                        "frame", frame, "camera_frame_number", navigationFrame.cameraFrameNumber,
                        "sample_elapsed_ms", capturedAt, "capture_elapsed_ns", navigationFrame.captureNanos,
                        "processing_ms", elapsedMs, "fx_px", navigationFrame.focalPx,
                        "left_m", meters?.get(0), "front_m", meters?.get(1), "right_m", meters?.get(2),
                        "left_valid", meters?.get(0)?.isFinite() == true,
                        "front_valid", meters?.get(1)?.isFinite() == true,
                        "right_valid", meters?.get(2)?.isFinite() == true))
                }
            }

            override fun onError() {
                glassesDepthFailed = true
                resetGlassesDepth(R.string.nav_phone_depth_error)
            }
            override fun onError(reason: String) {
                depthFailureDetails = reason
                onError()
                bind.tvGlassesDepthStatus.text = reason
                NavigationArchive.event("navigation.depth_unavailable", NavigationArchive.json("reason", reason))
                refreshPhoneStartup()
            }
        })
        resetGlassesDepth()
        bind.localPlanView.setObservationDrawnListener { cameraSeconds, captureMillis, generation, drawnMillis ->
            outdoorController?.onLocalMapDrawn(cameraSeconds, captureMillis, generation, drawnMillis)
        }
        ensureOutdoorPermissions()
        val visionSettings = outdoorController?.visionHintSettings()
        bind.switchVisionHints.isChecked = visionSettings?.enabled ?: true
        bind.switchVisionHints.setOnCheckedChangeListener { _, enabled ->
            val current = outdoorController?.visionHintSettings() ?: return@setOnCheckedChangeListener
            outdoorController?.updateVisionHintSettings(current.copy(enabled = enabled))
        }
        bind.btnNavigationRecords.setOnClickListener {
            startActivity(Intent(requireContext(), NavigationRecordsActivity::class.java))
        }
        bind.btnNaviIndoor.setOnClickListener {
            if (!NaviEntryPolicy.canOpen(routeRequestPending, NavigationArchive.activeSessionId() != null,
                outdoorNavigationActive.value || NavigationPlanManager.state.value is NavigationPlanManager.PlanState.InProgress)) {
                Toast.makeText(requireContext(), R.string.navi_indoor_busy, Toast.LENGTH_LONG).show()
            } else {
                // The host pauses its idle sensor/camera pipeline in onPause.
                voiceController?.release()
                updateIndoorVoiceButton(recording = false)
                TtsUtils.stop()
                startActivity(Intent(requireContext(), NaviIndoorActivity::class.java))
            }
        }
        singleNavigationArchiveSession = NavigationArchive.activeSessionId()?.takeIf {
            NavigationArchive.currentReason() == "outdoor_navigation" && !NavigationPlanManager.archiveTaskActive()
        }
        if (singleNavigationArchiveSession != null) showOutdoorActiveGroup()
        updateArchiveStatus()
        bind.btnVisionSettings.setOnClickListener { showVisionHintSettingsDialog() }
        bind.tvPhoneMapStartup.setOnClickListener {
            if (phoneStartupMessage == R.string.nav_phone_map_semantic_failed) {
                outdoorController?.retryPhoneSemanticModel()
                refreshPhoneStartup()
            }
            if (phoneStartupMessage == R.string.nav_phone_map_depth_failed) {
                androidx.appcompat.app.AlertDialog.Builder(requireContext()).setTitle("手机深度不可用")
                    .setMessage(depthFailureDetails ?: getString(R.string.nav_phone_map_depth_failed))
                    .setPositiveButton("知道了", null).show()
            }
        }
        bind.tvPhoneMapStartup.isClickable = false
        bind.btnPlanRoute.setOnClickListener {
            val controller = outdoorController ?: return@setOnClickListener
            if (routeRequestPending) {
                routeRequestPending = false
                NavigationArchive.event("navigation.cancelled", NavigationArchive.json(
                    "source", "cancel_while_planning", "mode", "outdoor"))
                if (NavigationPlanManager.archiveTaskActive()) {
                    NavigationPlanManager.cancel("navigation_cancelled_while_planning")
                }
                // endNavigation increments the controller's destination generation;
                // an in-flight route response cannot restart navigation afterward.
                controller.endNavigation()
                updateArchiveStatus()
                return@setOnClickListener
            }
            beginOutdoorNavigationRequest("start_navigation_button")
            NavigationArchive.event("user.action", NavigationArchive.json("action", "plan_route", "destination", bind.etEnd.text.toString()))
            controller.planRoute(bind.etEnd.text.toString())
        }
        bind.btnStartStop.setOnClickListener {
            NavigationArchive.event("user.action", NavigationArchive.json("action", "end_outdoor_navigation"))
            outdoorController?.endNavigation()
        }
        bind.btnCalibrateHeading.setOnClickListener {
            if (!useD455f.value) return@setOnClickListener
            NavigationArchive.event("user.action", NavigationArchive.json("action", "calibrate_heading"))
            outdoorController?.calibrateHeading()
        }
        bind.btnEndIndoor.setOnClickListener { finishIndoorPhase() }
        bind.etEnd.doOnTextChanged { text, _, _, _ ->
            if (text?.toString() != selectedArchiveDestination?.name) selectedArchiveDestination = null
            outdoorController?.searchDestination(text?.toString().orEmpty())
        }
        bind.btnIndoorSend.setOnClickListener { sendIndoorManualInput() }
        voiceController = VoiceInputController(requireActivity(), get<OkHttpClient>(named("webSocket")), object : VoiceInputController.Callbacks {
            override fun onListeningStarted() = updateIndoorVoiceButton(recording = true)
            override fun onTranscript(text: String) = handleIndoorTranscript(text)
            override fun onError(reason: VoiceErrorReason) = handleIndoorVoiceError(reason)
        })
        bind.btnIndoorVoice.setOnClickListener { voiceController?.toggle() }
        observePlan()
        observeRobotStatus()
        observeRobotLog()
        observeGlassesFeed()
    }

    override fun onResume() {
        super.onResume()
        outdoorController?.onResume()
        pendingVisualTarget?.let {
            pendingVisualTarget = null
            openShop(it, false)
        }
        updateArchiveStatus()
        outdoorPreviewActive.value = true
        updatePhoneCamera()
        glassesDepthHandler.post(phoneStartupTick)
        if (wantGlassesRender) {
            bind.vlcGlassesPreview.keepScreenOn = !useD455f.value && !indoorPhaseActive.value
            scheduleGlassesBluetoothRetry()
            glassesRetryCount = 0
            glassesWifiRestarts = 0
            lastGlassesPictureAt = SystemClock.elapsedRealtime()
            readyGlassesUrl()?.let(::startGlassesPlayback)
            if (glassesStreamOn) scheduleGlassesWifiCheck()
        }
    }

    override fun onPause() {
        outdoorPreviewActive.value = false
        glassesDepthHandler.removeCallbacks(phoneStartupTick)
        stopPhoneCamera()
        glassesDepthHandler.removeCallbacks(glassDepthTick)
        glassesDepthHandler.removeCallbacks(glassesBluetoothRetry)
        bind.vlcGlassesPreview.keepScreenOn = false
        outdoorController?.onPause()
        resetGlassesDepth()
        // A running glasses route can reuse the RTSP connection when the screen returns.
        if (!outdoorNavigationActive.value || useD455f.value) stopGlassesPlayback()
        super.onPause()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putBoolean(STATE_USE_D455F, useD455f.value)
        super.onSaveInstanceState(outState)
    }

    override fun onDestroyView() {
        glassesDepthHandler.removeCallbacks(glassesBluetoothRetry)
        glassesDepthHandler.removeCallbacks(phoneStartupTick)
        bind.localPlanView.setObservationDrawnListener(null)
        // View recreation must not split one navigation into multiple archives.
        // An explicit Activity finish is an actual exit; process death is recovered as interrupted.
        if (activity?.isFinishing == true && activity?.isChangingConfigurations != true) {
            NavigationArchive.event("navigation.exited", NavigationArchive.json("reason", "application_closed"))
            if (NavigationPlanManager.state.value is NavigationPlanManager.PlanState.InProgress) {
                NavigationPlanManager.cancel("application_closed")
            }
            else finishSingleNavigationArchive("application_closed")
        } else if (NavigationArchive.activeSessionId() != null) {
            NavigationArchive.event("navigation.view_recreated", NavigationArchive.json("recording_continues", true))
        }
        stopPhoneCamera()
        outdoorController?.onDestroy()
        outdoorController = null
        voiceController?.release()
        voiceController = null
        stopGlassesPlayback()
        glassesDepth?.close()
        glassesDepth = null
        libVLC?.release()
        libVLC = null
        wantGlassesRender = false
        if (glassesStreamOn) {
            glassesStreamOn = false
            GlassesManager.stopLiveStream()
        }
        super.onDestroyView()
    }

    /** 订阅 NavigationPlanManager 广播的多阶段计划状态，按当前阶段切换室内/室外模式内容 */
    private fun observePlan() {
        viewLifecycleOwner.lifecycleScope.launch {
            viewLifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                NavigationPlanManager.state.collect { renderPlanState(it) }
            }
        }
    }

    private fun observeRobotStatus() {
        viewLifecycleOwner.lifecycleScope.launch {
            viewLifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                RobotConnectionManager.connectionState.collect { state ->
                    bind.tvRobotStatus.text = when (state) {
                        is RobotConnectionManager.ConnectionState.Idle -> getString(R.string.robot_status_disconnected)
                        is RobotConnectionManager.ConnectionState.Connecting -> getString(R.string.robot_status_connecting)
                        is RobotConnectionManager.ConnectionState.Connected -> getString(R.string.robot_status_connected)
                        is RobotConnectionManager.ConnectionState.Failed -> getString(R.string.robot_status_failed_fmt, state.reason)
                    }
                }
            }
        }
    }

    private fun observeRobotLog() {
        viewLifecycleOwner.lifecycleScope.launch {
            viewLifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                RobotConversationLog.entries.collect { entries -> renderRobotLog(entries) }
            }
        }
    }

    private fun outdoorCameraSource() = if (useD455f.value) "d455f" else "phone"

    private fun updatePhoneCamera() {
        val controller = outdoorController ?: return
        if (!outdoorPreviewActive.value || useD455f.value || indoorPhaseActive.value) {
            stopPhoneCamera()
            return
        }
        if (!controller.hasCameraPermission()) {
            bind.tvCameraStatus.setText(R.string.nav_phone_camera_permission)
            return
        }
        if (phoneCamera != null) return
        bind.tvCameraStatus.setText(R.string.nav_phone_camera_starting)
        controller.setPhoneCameraActive(true)
        phoneCameraFailed = false
        glassesDepthFailed = false
        bind.ivColorPreview.keepScreenOn = true
        lastPhonePoseAt = 0L
        lastPhonePoseReceivedAt = -1L
        lastPhoneStatusAt = 0L
        val depth = glassesDepth ?: return
        phoneCamera = PhoneNavigationCamera(requireContext(), ::onPhoneCameraFrame, depth::onPhoneMotion) {
            stopPhoneCamera()
            phoneCameraFailed = true
            resetGlassesDepth()
            bind.tvCameraStatus.setText(R.string.nav_phone_camera_error)
            refreshPhoneStartup()
        }.also { it.start() }
    }

    private fun stopPhoneCamera() {
        phoneCamera?.close()
        phoneCamera = null
        phoneTrackingActive = false
        lastPhoneFrameAt = -1L
        lastPhonePoseReceivedAt = -1L
        phonePreviewPixels = null
        bind.ivColorPreview.removeCallbacks(drawPhonePreview)
        glassesDepth?.resetPhoneTracking()
        bind.ivColorPreview.keepScreenOn = false
        outdoorController?.setPhoneCameraActive(false)
    }

    private fun onPhoneCameraFrame(frame: PhoneNavigationCamera.Frame) {
        if (phoneCamera == null || useD455f.value || indoorPhaseActive.value) return
        val controller = outdoorController ?: return
        val now = SystemClock.elapsedRealtime()
        lastPhoneFrameAt = now
        controller.onPhoneViewDirection(frame.imuTurn, frame.cameraToInertial)
        val heading = controller.phoneCaptureHeading(frame.magneticHeading)
        controller.offerPhoneVisionFrame(frame.colors, frame.capturedAt)
        val postPreview = phonePreviewPixels == null
        phonePreviewPixels = frame.colors
        if (postPreview) bind.ivColorPreview.postOnAnimation(drawPhonePreview)
        val navigating = outdoorNavigationActive.value
        if (phoneTrackingActive != navigating) {
            phoneTrackingActive = navigating
            lastPhonePoseAt = 0L
            lastPhonePoseReceivedAt = -1L
            glassesDepth?.resetPhoneTracking()
            Log.i("PhonePose", "navigation_tracking=$navigating")
        }
        if (frame.capturedAt - lastPhoneStatusAt >= 200L) {
            lastPhoneStatusAt = frame.capturedAt
            val poseStatus = getString(when {
                !navigating -> R.string.nav_phone_pose_standby
                lastPhonePoseReceivedAt >= 0L && now - lastPhonePoseReceivedAt < 1500L -> R.string.nav_phone_pose_tracking
                lastPhonePoseAt != 0L -> R.string.nav_phone_pose_recovering
                else -> R.string.nav_phone_pose_waiting
            })
            val turn = if (frame.imuTurn.isFinite()) String.format(Locale.CHINA, "%+.0f°", frame.imuTurn) else "—"
            bind.tvCameraStatus.text = getString(R.string.nav_phone_camera_live, turn, poseStatus)
            if (lastGlassesProjectionAt >= 0L) updateGlassesProjectionState(SystemClock.elapsedRealtime())
        }
        if (!glassesDepthFailed) {
            glassesDepth?.samplePhone(frame, bind.glassesLocalPreviewGroup.visibility == View.VISIBLE,
                navigating, navigating && controller.canPlanGlassesFrame(), heading, ::onPhoneTracking)
        }
    }

    private fun onPhoneTracking(capturedAt: Long, pose: GlassesPose?, heading: Float) {
        if (!outdoorNavigationActive.value || phoneCamera == null || useD455f.value || indoorPhaseActive.value) return
        if (pose == null) {
            if (lastPhonePoseAt != 0L) lastPhonePoseAt = -1L
            lastPhonePoseReceivedAt = -1L
            lastPhoneStatusAt = 0L
        } else {
            if (capturedAt < lastPhonePoseAt) return
            if (lastPhonePoseAt <= 0L) Log.i("PhonePose", "first_navigation_pose_ms=$capturedAt")
            lastPhonePoseAt = capturedAt
            lastPhonePoseReceivedAt = SystemClock.elapsedRealtime()
        }
        outdoorController?.onPhonePose(capturedAt, pose, heading)
    }

    private fun refreshPhoneStartup() {
        if (!isResumed || !outdoorNavigationActive.value || useD455f.value || indoorPhaseActive.value) {
            phoneStartupSince = -1L
            phoneStartupSpokeMovement = false
            phoneStartupMapReady = false
            phoneStartupAligning = false
            phoneStartupMessage = 0
            bind.tvPhoneMapStartup.visibility = View.GONE
            return
        }
        val now = SystemClock.elapsedRealtime()
        if (phoneStartupSince < 0L) phoneStartupSince = now
        val model = outdoorController?.phoneSemanticState()
        val message = when {
            phoneCameraFailed -> R.string.nav_phone_map_camera_failed
            lastPhoneFrameAt < 0L || now - lastPhoneFrameAt >= 1500L -> R.string.nav_phone_map_camera
            glassesDepthFailed -> R.string.nav_phone_map_depth_failed
            model == PhoneSemanticState.FAILED -> R.string.nav_phone_map_semantic_failed
            model == PhoneSemanticState.RETRYING -> R.string.nav_phone_map_retrying
            model == PhoneSemanticState.LOADING -> R.string.nav_phone_map_loading
            model == PhoneSemanticState.WARMING -> R.string.nav_phone_map_warming
            phoneStartupMapReady -> if (phoneStartupAligning) R.string.nav_phone_map_aligning else 0
            lastGlassesDepthAt <= 0L -> R.string.nav_phone_map_depth
            lastPhonePoseReceivedAt < phoneStartupSince && now - phoneStartupSince >= 4000L -> R.string.nav_phone_map_move
            lastPhonePoseReceivedAt < 0L || now - lastPhonePoseReceivedAt >= 1500L -> R.string.nav_phone_map_position
            else -> R.string.nav_phone_map_building
        }
        if (message == phoneStartupMessage) return
        phoneStartupMessage = message
        val view = bind.tvPhoneMapStartup
        view.visibility = if (message == 0) View.GONE else View.VISIBLE
        view.isClickable = message == R.string.nav_phone_map_semantic_failed || message == R.string.nav_phone_map_depth_failed
        if (message != 0) {
            view.setText(message)
            if (message == R.string.nav_phone_map_depth_failed) depthFailureDetails?.let { view.text = it }
            NavigationArchive.event("navigation.phone_startup_status", NavigationArchive.json(
                "stage", resources.getResourceEntryName(message), "elapsed_ms", now - phoneStartupSince))
        }
        if (message == R.string.nav_phone_map_move && !phoneStartupSpokeMovement) {
            phoneStartupSpokeMovement = true
            TtsUtils.speak(getString(message))
        }
    }

    private fun switchOutdoorCamera() {
        val previous = outdoorCameraSource()
        finishCalibrationRecording()
        useD455f.value = !useD455f.value
        if (!useD455f.value) glassesWifiPermissionRequested = false
        lastSpokenGuidance = null
        TtsUtils.stop()
        if (!indoorPhaseActive.value) NavigationRecording.selectCamera(outdoorCameraSource())
        NavigationArchive.event("navigation.camera_source_changed", NavigationArchive.json(
            "previous_source", previous, "camera_source", outdoorCameraSource()))
        renderOutdoorCameraSelection()
        resetGlassesDepth()
        glassesDepthFailed = false
        updatePhoneCamera()
        refreshPhoneStartup()
        ensureOutdoorPermissions()
    }

    private fun renderOutdoorCameraSelection() {
        val d455f = useD455f.value
        bind.btnSwitchOutdoorCamera.setText(if (d455f) R.string.nav_switch_to_phone else R.string.nav_switch_to_d455f)
        bind.vlcGlassesPreview.visibility = View.GONE
        bind.btnGlassesFocalLength.visibility = View.GONE
        bind.btnGlassesCalibrationRecord.visibility = View.GONE
        bind.btnGlassesCalibrationShare.visibility = View.GONE
        bind.btnGlassesMappingCapture.visibility = View.GONE
        bind.switchGlassesLocalPreview.setText(R.string.nav_phone_local_preview)
        bind.switchGlassesObstaclePreview.setText(R.string.nav_phone_obstacle_preview)
        if (d455f) {
            bind.tvCameraStatus.setText(R.string.nav_camera_waiting)
        } else {
            bind.tvCameraStatus.setText(R.string.nav_phone_camera_starting)
        }
        bind.tvColorPreviewLabel.setText(if (d455f) R.string.nav_color_preview_label_camera else R.string.nav_color_preview_label_phone)
        bind.tvDepthPreviewLabel.setText(R.string.nav_depth_preview_d455f)
        bind.tvDepthPreviewLabel.visibility = if (d455f) View.VISIBLE else View.GONE
        bind.ivColorPreview.setImageDrawable(null)
        bind.ivColorPreview.visibility = View.VISIBLE
        bind.ivDepthPreview.visibility = if (d455f) View.VISIBLE else View.GONE
        bind.groupGlassesDepth.visibility = if (d455f) View.GONE else View.VISIBLE
        if (d455f) bind.switchGlassesObstaclePreview.isChecked = false
        bind.groupD455fDistances.visibility = if (d455f) View.VISIBLE else View.GONE
        bind.btnCalibrateHeading.visibility = View.GONE
        bind.btnCalibrateHeading.isEnabled = false
        bind.tvVinsStatus.visibility = if (d455f) View.VISIBLE else View.GONE
        bind.tvSemanticStatus.text = if (d455f) "" else getString(R.string.nav_phone_depth_waiting)
        bind.switchGlassesObstaclePreview.visibility = if (BuildConfig.DEBUG && !d455f) View.VISIBLE else View.GONE
        renderGlassesSingleFramePreview()
        outdoorController?.setDepthCameraEnabled(d455f && !indoorPhaseActive.value)
    }

    private fun updateCalibrationRecordingButtons() {
        val recording = calibrationRecording != null
        bind.btnGlassesCalibrationRecord.setText(if (recording) {
            R.string.nav_glasses_calibration_record_stop
        } else R.string.nav_glasses_calibration_record_start)
        bind.btnGlassesCalibrationRecord.isEnabled = !finishingCalibrationRecording &&
            (recording || glassesFirstFrame) && glassesPlayer?.isPlaying == true
        bind.btnGlassesCalibrationShare.visibility = View.GONE
    }

    private fun latestCalibrationVideo(): File? = calibrationDirectory.listFiles()
        ?.filter { it != calibrationRecording }
        ?.flatMap { it.listFiles().orEmpty().asList() }
        ?.filter { it.isFile && it.length() > 0 }
        ?.maxByOrNull { it.lastModified() }

    private fun toggleCalibrationRecording() {
        if (calibrationRecording != null) {
            finishCalibrationRecording()
            return
        }
        val player = glassesPlayer ?: return
        if (!player.isPlaying || useD455f.value || indoorPhaseActive.value) return
        val directory = File(calibrationDirectory, System.currentTimeMillis().toString())
        if (directory.mkdirs() && player.record(directory.absolutePath)) {
            calibrationRecording = directory
        } else {
            directory.delete()
            Toast.makeText(requireContext(), R.string.nav_glasses_calibration_record_failed, Toast.LENGTH_SHORT).show()
        }
        updateCalibrationRecordingButtons()
    }

    private fun finishCalibrationRecording() {
        val directory = calibrationRecording ?: return
        if (finishingCalibrationRecording) return
        val player = glassesPlayer ?: return
        finishingCalibrationRecording = player.record(null)
        if (!finishingCalibrationRecording) {
            calibrationRecording = null
            directory.delete()
        }
        updateCalibrationRecordingButtons()
    }

    private fun shareCalibrationRecording() {
        val video = latestCalibrationVideo() ?: return
        val ctx = requireContext()
        val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", video)
        val intent = Intent(Intent.ACTION_SEND).apply {
            type = "video/*"
            putExtra(Intent.EXTRA_STREAM, uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        startActivity(Intent.createChooser(intent, getString(R.string.nav_glasses_calibration_share)))
    }

    private fun sampleGlassesDepth(player: VlcMediaPlayer, picture: Int) {
        val track = player.currentVideoTrack ?: return
        if (track.width <= 0 || track.height <= 0) return
        if (track.width != GlassesDepthSampler.VIDEO_WIDTH || track.height != GlassesDepthSampler.VIDEO_HEIGHT) {
            val mismatch = R.string.nav_glasses_depth_profile_mismatch
            if (bind.tvGlassesDepthStatus.text != getText(mismatch)) resetGlassesDepth(mismatch)
            return
        }
        val surface = bind.vlcGlassesPreview.findViewById<SurfaceView>(org.videolan.R.id.surface_video) ?: return
        val focal = glassesDepthFocal.takeIf { it.isFinite() }
            ?.times(MonocularDepth.WIDTH.toFloat() / GlassesDepthSampler.VIDEO_WIDTH)
        val controller = outdoorController ?: return
        val preview = bind.glassesLocalPreviewGroup.visibility == View.VISIBLE
        if (picture != lastSampledGlassesPicture && picture > 0 &&
            glassesDepth?.sample(surface, focal, preview, controller.canPlanGlassesFrame(),
                controller.glassesCaptureHeading()) == true) {
            lastSampledGlassesPicture = picture
        }
    }

    private fun restartGlassesDepthTick() {
        glassesDepthHandler.removeCallbacks(glassDepthTick)
        glassesDepthHandler.post(glassDepthTick)
    }

    private fun updateGlassesProjectionState(now: Long) {
        val state = GlassesDepthProjection.previewState(lastGlassesProjectionAt, now, latestGlassesDepthProjected)
        if (state == glassesProjectionState) return
        Log.d("GlassesPreview", "state=$state age_ms=${now - lastGlassesProjectionAt}")
        if (state == GlassesDepthProjection.PreviewState.WAITING) clearGlassesProjection()
        else renderGlassesProjectionState(state)
    }

    private fun renderGlassesProjectionState(state: GlassesDepthProjection.PreviewState) {
        glassesProjectionState = state
        val updating = state == GlassesDepthProjection.PreviewState.UPDATING
        val legend = getString(if (updating) R.string.nav_glasses_local_preview_updating
            else R.string.nav_glasses_local_preview_legend)
        bind.tvGlassesLocalPreviewLegend.text = legend
        bind.glassesLocalPreview.contentDescription = legend
        bind.glassesLocalPreview.alpha = if (updating) 0.55f else 1f
    }

    private fun clearGlassesProjection() {
        lastGlassesProjectionAt = -1L
        latestGlassesDepthProjected = false
        renderGlassesProjectionState(GlassesDepthProjection.PreviewState.WAITING)
        val status = if (glassesDepthFocal.isFinite()) R.string.nav_glasses_local_preview_waiting
        else R.string.nav_glasses_local_preview_uncalibrated
        bind.glassesLocalPreview.setPlan(null, getString(status))
    }

    private fun resetGlassesDepth(status: Int = R.string.nav_phone_depth_waiting) {
        glassesDepth?.invalidate()
        clearGlassesProjection()
        if (mappingCaptureActive) {
            glassesDepth?.cancelMappingCapture()
            glassesDepthHandler.removeCallbacks(finishMappingCapture)
            mappingCaptureActive = false
            bind.btnGlassesMappingCapture.setText(R.string.nav_glasses_mapping_capture)
        }
        bind.btnGlassesMappingCapture.isEnabled = false
        outdoorController?.clearGlassesDepth()
        lastGlassesDepthAt = 0L
        bind.ivGlassesDepth.setImageDrawable(null)
        bind.ivGlassesDepth.visibility = View.GONE
        bind.tvGlassesDepthStatus.setText(status)
        bind.tvGlassesDistances.text = if (glassesDepthFocal.isFinite()) {
            getString(R.string.nav_glasses_depth_distances, "—", "—", "—")
        } else getString(R.string.nav_glasses_depth_unscaled)
    }

    private fun configureGlassesFocalLength() {
        val field = EditText(requireContext()).apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
            if (glassesDepthFocal.isFinite()) setText(glassesDepthFocal.toString())
        }
        val dialog = androidx.appcompat.app.AlertDialog.Builder(requireContext())
            .setTitle(R.string.nav_glasses_depth_calibrate)
            .setMessage(R.string.nav_glasses_depth_focal_help)
            .setView(field)
            .setNegativeButton(android.R.string.cancel, null)
            .setPositiveButton(android.R.string.ok, null)
            .create()
        dialog.show()
        dialog.getButton(androidx.appcompat.app.AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val text = field.text.toString().trim()
            val focal = text.toFloatOrNull()
            if (text.isNotEmpty() && (focal == null || !focal.isFinite() || focal <= 0f)) {
                field.error = getString(R.string.nav_glasses_depth_focal_invalid)
                return@setOnClickListener
            }
            glassesDepthFocal = focal ?: Float.NaN
            requireContext().getSharedPreferences("glasses-calibration", 0).edit()
                .putFloat("fx_1632", glassesDepthFocal).apply()
            resetGlassesDepth()
            dialog.dismiss()
        }
    }

    private fun observeGlassesFeed() {
        viewLifecycleOwner.lifecycleScope.launch {
            viewLifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
                launch {
                    combine(
                        GlassesManager.connectionState,
                        GlassesManager.batteryState,
                        useD455f,
                        indoorPhaseActive,
                        combine(outdoorPreviewActive, outdoorNavigationActive) { preview, navigation ->
                            preview || navigation
                        }
                    ) { conn, battery, d455f, indoor, outdoor ->
                        val status = when {
                            conn is GlassesManager.ConnectionState.PermissionDenied -> R.string.nav_glasses_bluetooth_permission
                            conn is GlassesManager.ConnectionState.Failed -> R.string.nav_glasses_bluetooth_missing
                            conn is GlassesManager.ConnectionState.Scanning -> R.string.nav_glasses_bluetooth_scanning
                            conn !is GlassesManager.ConnectionState.Connected -> R.string.nav_glasses_waiting
                            battery == null -> R.string.nav_glasses_checking_battery
                            battery.level <= 30 -> R.string.nav_glasses_low_battery
                            else -> R.string.nav_glasses_connecting
                        }
                        val wantsPreview = false
                        val glassesReady = status == R.string.nav_glasses_connecting
                        GlassesFeedDecision(
                            streamOn = (wantsPreview || indoor) && glassesReady,
                            keepWifiConnected = outdoor && d455f && !indoor && glassesReady,
                            render = wantsPreview,
                            status = status)
                    }.distinctUntilChanged().collect(::applyGlassesFeedDecision)
                }
                launch {
                    combine(GlassesManager.liveUrl, GlassesManager.liveWifiConnected) { url, wifi ->
                        url?.trimEnd('/')?.takeIf { wifi && it.isNotBlank() }
                    }.distinctUntilChanged().collect { url ->
                        if (url == null) {
                            if (glassesPlaybackUrl != null) {
                                stopGlassesPlayback()
                            }
                            if (canReconnectGlasses()) {
                                renderGlassesStatus(R.string.nav_glasses_connecting)
                                scheduleGlassesWifiCheck()
                            }
                        } else {
                            startGlassesPlayback(url)
                        }
                    }
                }
            }
        }
    }

    private fun applyGlassesFeedDecision(decision: GlassesFeedDecision) {
        if (decision.render && !wantGlassesRender && glassesPlayer == null) {
            glassesRetryCount = 0
            glassesWifiRestarts = 0
        }
        wantGlassesRender = decision.render
        bind.vlcGlassesPreview.keepScreenOn = decision.render && isResumed
        scheduleGlassesBluetoothRetry()
        if (!decision.keepWifiConnected && (!decision.render || !decision.streamOn)) {
            stopGlassesPlayback()
        }
        if (decision.render) {
            if (glassesFirstFrame && glassesPlayer?.isPlaying == true) renderGlassesPictureStatus()
            else renderGlassesStatus(decision.status)
        }
        // Keep the established glasses RTSP session during a foreground source switch.
        // Reopening that session after TEARDOWN can stall on the glasses firmware.
        val streamOn = decision.streamOn || (decision.keepWifiConnected && glassesStreamOn)
        if (streamOn != glassesStreamOn) {
            glassesStreamOn = streamOn
            if (streamOn) {
                glassesStreamStartedAt = SystemClock.elapsedRealtime()
                startGlassesLiveStreamWithPermission()
            } else {
                GlassesManager.stopLiveStream()
            }
        }
        if (decision.render && streamOn) {
            val url = readyGlassesUrl()
            if (url != null) startGlassesPlayback(url)
            else scheduleGlassesWifiCheck()
        }
    }

    private val glassesWifiCheck = Runnable {
        if (canReconnectGlasses() && readyGlassesUrl() == null) restartGlassesWifi()
    }

    private fun scheduleGlassesBluetoothRetry() {
        glassesDepthHandler.removeCallbacks(glassesBluetoothRetry)
        if (isResumed && wantGlassesRender &&
            GlassesManager.connectionState.value is GlassesManager.ConnectionState.Failed) {
            glassesDepthHandler.postDelayed(glassesBluetoothRetry, GLASSES_BLUETOOTH_RETRY_MS)
        }
    }

    private fun scheduleGlassesWifiCheck() {
        glassesRetryHandler.removeCallbacks(glassesWifiCheck)
        glassesRetryHandler.postDelayed(glassesWifiCheck, 15_000L)
    }

    private fun canReconnectGlasses(): Boolean =
        isResumed && wantGlassesRender && glassesStreamOn && !useD455f.value && !indoorPhaseActive.value

    private fun restartGlassesWifi() {
        if (!canReconnectGlasses() || glassesWifiRestarts >= 1) {
            renderGlassesStatus(R.string.nav_glasses_stream_error)
            return
        }
        glassesWifiRestarts++
        glassesRetryCount = 0
        Log.i(TAG_GLASSES_FEED, "restarting_glasses_wifi")
        renderGlassesStatus(R.string.nav_glasses_connecting)
        GlassesManager.stopLiveStream()
        glassesRetryHandler.postDelayed({
            if (canReconnectGlasses()) {
                glassesStreamStartedAt = SystemClock.elapsedRealtime()
                startGlassesLiveStreamWithPermission()
                scheduleGlassesWifiCheck()
            }
        }, GLASSES_RECONNECT_DELAY_MS)
    }

    private fun startGlassesLiveStreamWithPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(requireContext(), Manifest.permission.NEARBY_WIFI_DEVICES)
            != PackageManager.PERMISSION_GRANTED
        ) {
            renderGlassesStatus(R.string.nav_glasses_permission)
            if (!glassesWifiPermissionRequested) {
                glassesWifiPermissionRequested = true
                permissionLauncher.launch(arrayOf(Manifest.permission.NEARBY_WIFI_DEVICES))
            }
            return
        }
        GlassesManager.startLiveStream()
    }

    private fun renderGlassesStatus(status: Int) {
        if (useD455f.value || indoorPhaseActive.value) return
        bind.tvCameraStatus.setText(status)
        bind.tvCameraStatus.setOnClickListener(when (status) {
            R.string.nav_glasses_bluetooth_missing, R.string.nav_glasses_bluetooth_permission ->
                View.OnClickListener {
                    glassesDepthHandler.removeCallbacks(glassesBluetoothRetry)
                    activity?.let { GlassesManager.requestPermissionsAndScan(it) }
                }
            R.string.nav_glasses_stream_error -> View.OnClickListener {
                glassesWifiRestarts = 0
                restartGlassesWifi()
            }
            else -> null
        })
        bind.tvCameraStatus.isClickable = status == R.string.nav_glasses_bluetooth_missing ||
            status == R.string.nav_glasses_bluetooth_permission || status == R.string.nav_glasses_stream_error
    }

    private fun readyGlassesUrl(): String? = GlassesManager.liveUrl.value?.trimEnd('/')
        ?.takeIf { it.isNotBlank() && GlassesManager.liveWifiConnected.value }

    private fun startGlassesPlayback(url: String) {
        if (!isResumed || !wantGlassesRender || useD455f.value || indoorPhaseActive.value ||
            readyGlassesUrl() != url || glassesPlaybackUrl == url) return
        stopGlassesPlayback(resetRetries = false)
        val ctx = context ?: return
        val vlc = libVLC ?: LibVLC(ctx, arrayListOf("--rtsp-tcp")).also { libVLC = it }
        val player = VlcMediaPlayer(vlc)
        glassesPlayer = player
        glassesPlaybackUrl = url
        glassesPlaybackStartedAt = SystemClock.elapsedRealtime()
        renderGlassesStatus(R.string.nav_glasses_waiting_frame)
        Log.i(TAG_GLASSES_FEED, "player_open attempt=${glassesRetryCount + 1}")
        player.setEventListener { event ->
            if (player !== glassesPlayer) return@setEventListener
            when (event.type) {
                VlcMediaPlayer.Event.RecordChanged -> if (!event.recording) {
                    calibrationRecording = null
                    finishingCalibrationRecording = false
                    updateCalibrationRecordingButtons()
                }
                VlcMediaPlayer.Event.Playing, VlcMediaPlayer.Event.Vout -> checkGlassesFirstFrame()
                VlcMediaPlayer.Event.EncounteredError, VlcMediaPlayer.Event.EndReached ->
                    glassesRetryHandler.post { if (player === glassesPlayer) retryGlassesPlayback(url) }
            }
        }
        try {
            player.attachViews(bind.vlcGlassesPreview, null, false, false)
            val media = Media(vlc, Uri.parse(url))
            try {
                media.addOption(":no-audio")
                media.addOption(":network-caching=300")
                // The glasses can take several seconds to answer DESCRIBE after Wi-Fi is ready.
                media.addOption(":ipv4-timeout=$GLASSES_RTSP_HANDSHAKE_TIMEOUT_MS")
                player.media = media
            } finally {
                media.release()
            }
            player.play()
            glassesRetryHandler.postDelayed(glassesFirstFrameTimeout, GLASSES_FIRST_FRAME_TIMEOUT_MS)
        } catch (error: Exception) {
            Log.w(TAG_GLASSES_FEED, "Unable to start glasses playback", error)
            retryGlassesPlayback(url)
        }
    }

    private fun checkGlassesFirstFrame() {
        val player = glassesPlayer ?: return
        if (glassesFirstFrame || !player.isPlaying) return
        val picture = displayedGlassesPictures(player)
        if (picture <= 0) return
        lastGlassesPicture = picture
        lastGlassesPictureAt = SystemClock.elapsedRealtime()
        glassesFirstFrame = true
        glassesWifiRestarts = 0
        glassesRetryHandler.removeCallbacks(glassesFirstFrameTimeout)
        glassesRetryCount = 0
        updateCalibrationRecordingButtons()
        renderGlassesPictureStatus()
        val now = SystemClock.elapsedRealtime()
        Log.i(TAG_GLASSES_FEED, "first_frame player_ms=${now - glassesPlaybackStartedAt} " +
            "stream_ms=${now - glassesStreamStartedAt}")
    }

    private fun displayedGlassesPictures(player: VlcMediaPlayer): Int {
        val media = player.media ?: return 0
        return try {
            media.stats?.displayedPictures ?: 0
        } finally {
            media.release()
        }
    }

    private fun renderGlassesPictureStatus() {
        if (useD455f.value || indoorPhaseActive.value) return
        val track = glassesPlayer?.currentVideoTrack
        if (track != null && track.width > 0 && track.height > 0) {
            bind.tvCameraStatus.setOnClickListener(null)
            bind.tvCameraStatus.isClickable = false
            bind.tvCameraStatus.text = getString(R.string.nav_glasses_video_size, track.width, track.height)
        } else {
            renderGlassesStatus(R.string.nav_glasses_playing)
        }
    }

    private fun retryGlassesPlayback(url: String) {
        Log.w(TAG_GLASSES_FEED, "player_failed attempt=${glassesRetryCount + 1}")
        stopGlassesPlayback(resetRetries = false)
        if (glassesRetryCount >= maxGlassesRetries) {
            restartGlassesWifi()
            return
        }
        renderGlassesStatus(R.string.nav_glasses_waiting_frame)
        glassesRetryCount++
        glassesRetryHandler.postDelayed({ startGlassesPlayback(url) }, 500L * glassesRetryCount)
    }

    private fun stopGlassesPlayback(resetRetries: Boolean = true) {
        glassesFirstFrame = false
        lastSampledGlassesPicture = 0
        glassesRetryHandler.removeCallbacksAndMessages(null)
        if (resetRetries) glassesRetryCount = 0
        glassesPlaybackUrl = null
        val player = glassesPlayer ?: return
        resetGlassesDepth()
        finishCalibrationRecording()
        glassesPlayer = null
        player.setEventListener(null)
        try {
            player.stop()
            if (player.vlcVout.areViewsAttached()) player.detachViews()
        } finally {
            player.release()
            calibrationRecording = null
            finishingCalibrationRecording = false
            updateCalibrationRecordingButtons()
        }
    }

    private fun renderRobotLog(entries: List<RobotConversationLog.Entry>) {
        bind.containerRobotLog.removeAllViews()
        if (entries.isEmpty()) {
            val empty = TextView(context).apply {
                text = getString(R.string.robot_log_empty)
                setTextColor(ContextCompat.getColor(requireContext(), R.color.color_text_muted))
                textSize = 13f
            }
            bind.containerRobotLog.addView(empty)
            return
        }
        entries.forEach { entry ->
            val row = TextView(context).apply {
                text = getString(R.string.robot_log_entry_fmt, entry.timestamp, entry.instruction, entry.resultSummary)
                setTextColor(ContextCompat.getColor(requireContext(), R.color.color_text))
                textSize = 13f
                setPadding(0, resources.getDimensionPixelSize(R.dimen.dp_6), 0, 0)
            }
            bind.containerRobotLog.addView(row)
            bind.sv.doOnLayout {
                bind.sv.fullScroll(View.FOCUS_DOWN)
            }
        }
    }

    private fun renderPlanState(state: NavigationPlanManager.PlanState) {
        val inProgress = state as? NavigationPlanManager.PlanState.InProgress
        val phase = inProgress?.let { it.plan.phases[it.phaseIndex] }

        if (inProgress != null && phase != null) {
            bind.tvPhaseStatus.visibility = View.VISIBLE
            bind.tvPhaseStatus.text = buildPhaseStatusText(inProgress)
        } else {
            bind.tvPhaseStatus.visibility = View.GONE
        }

        val showIndoor = phase?.mode == "indoor"
        bind.groupIndoorMode.visibility = if (showIndoor) View.VISIBLE else View.GONE
        bind.groupOutdoorMode.visibility = if (showIndoor) View.GONE else View.VISIBLE
        if (indoorPhaseActive.value != showIndoor) {
            if (showIndoor) {
                finishCalibrationRecording()
                bind.switchGlassesObstaclePreview.isChecked = false
                NavigationRecording.selectCamera(null)
            }
            indoorPhaseActive.value = showIndoor
            resetGlassesDepth()
            updatePhoneCamera()
        }
        outdoorController?.setDepthCameraEnabled(useD455f.value && !showIndoor)

        if (inProgress != null &&
            (inProgress.planId != lastDispatchedPlanId || inProgress.phaseIndex != lastDispatchedPhaseIndex)
        ) {
            lastDispatchedPlanId = inProgress.planId
            lastDispatchedPhaseIndex = inProgress.phaseIndex
            if (showIndoor) {
                dispatchIndoorInstruction(phase!!.description)
            } else {
                enterOutdoorPhase(inProgress.plan.destination)
            }
        }

        if (state is NavigationPlanManager.PlanState.Completed) {
            outdoorNavigationActive.value = false
            if (!lastAnnouncedCompleted) {
                lastAnnouncedCompleted = true
                bind.root.announceA11y(getString(R.string.nav_all_phases_done))
            }
            showOutdoorSelectGroup()
        } else {
            lastAnnouncedCompleted = false
        }

        if (state is NavigationPlanManager.PlanState.Idle) {
            lastDispatchedPhaseIndex = -1
            lastDispatchedPlanId = -1
        }
        updateArchiveStatus()
    }

    /** 拼出顶部状态区文案：AgentFragment 下发的完整指令 + 当前任务 + 下一步任务（若还有） */
    private fun buildPhaseStatusText(inProgress: NavigationPlanManager.PlanState.InProgress): String {
        val total = inProgress.plan.phases.size
        val currentPhase = inProgress.plan.phases[inProgress.phaseIndex]
        val currentLine = getString(
            R.string.nav_phase_status_fmt,
            inProgress.phaseIndex + 1, total, currentPhase.description
        )
        val lines = mutableListOf(
            getString(R.string.nav_instruction_dispatch_fmt, inProgress.plan.rawInstruction),
            getString(R.string.nav_current_task_fmt, currentLine)
        )
        inProgress.plan.phases.getOrNull(inProgress.phaseIndex + 1)?.let { next ->
            val nextLine = getString(R.string.nav_phase_status_fmt, inProgress.phaseIndex + 2, total, next.description)
            lines += getString(R.string.nav_next_task_fmt, nextLine)
        }
        return lines.joinToString("\n")
    }

    /** 把当前室内阶段的指令下发给机器狗：清空旧记录后重新下发。是否要打断上一轮未结束的任务由
     * RobotConnectionManager.sendIndoorInstruction 内部按 turn 状态决定（steer 还是 task），这里不再
     * 显式调用 cancelIndoorInstruction——那样会产生一个不等待、也不针对具体 turn 的 abort，容易打到
     * 刚提交的新指令上，导致新指令一下发就收到 interrupted。
     * 只把 final_text/error 写入 RobotConversationLog，text_chunk/plan/batch_result/node_state/
     * task_state/status 等中间态事件不展示也不播报，避免刷屏（参考 robonix-client-android 的
     * ChatViewModel.handlePilotEvent：只有最终结果和错误会进入可见的消息列表）。 */
    private fun dispatchIndoorInstruction(instruction: String) {
        NavigationPlanManager.beginRecordingIfNeeded()
        NavigationArchive.event("navigation.started", NavigationArchive.json(
            "mode", "indoor", "instruction", instruction,
            "start_input", bind.etStart.text.toString(), "start_mode", "current_phone_location",
            "start_location", archiveStartLocation()))
        updateArchiveStatus()
        RobotConversationLog.clear()
        dispatchInstructionToRobot(instruction)
    }

    private fun dispatchInstructionToRobot(instruction: String) {
        val session = NavigationArchive.activeSessionId()
        NavigationArchive.event("indoor.instruction", NavigationArchive.json("text", instruction))
        RobotConnectionManager.sendIndoorInstruction(
            text = instruction,
            onEvent = { event ->
                NavigationArchive.eventFor(session, "indoor.robot_event", NavigationArchive.json(
                    "kind", event.kind, "final_text", event.finalText
                ))
                // 只把 final_text 写入可见记录；plan/batch_result/node_state/task_state/status 等中间态
                // 事件只用于 RobotConnectionManager 内部维护 turn 状态，不展示也不播报——参考
                // robonix-client-android 的 ChatViewModel.handlePilotEvent：这些事件只会落进它自己的
                // 二级 timeline（折叠、限容），从不进入主消息列表，否则同一状态反复下发会在列表里刷屏。
                if (event.kind == "final_text" && event.finalText.isNotBlank()) {
                    RobotConversationLog.append(instruction, event.finalText, event.kind)
                }
            },
            onError = { error ->
                NavigationArchive.eventFor(session, "indoor.robot_error", NavigationArchive.json("message", error))
                RobotConversationLog.append(instruction, error, "error")
            },
        )
    }

    private fun sendIndoorManualInput() {
        val text = bind.etIndoorInput.text.toString().trim()
        if (text.isEmpty()) return
        bind.etIndoorInput.setText("")
        sendIndoorFreeformInstruction(text)
    }

    private fun handleIndoorTranscript(text: String) {
        updateIndoorVoiceButton(recording = false)
        sendIndoorFreeformInstruction(text)
    }

    /** 用户手动输入/语音下发的自由指令：结果追加进现有下发记录（不清空历史）。是否打断上一轮同样交给
     * RobotConnectionManager.sendIndoorInstruction 按 turn 状态决定，不在这里显式 abort。 */
    private fun sendIndoorFreeformInstruction(text: String) {
        dispatchInstructionToRobot(text)
    }

    private fun updateIndoorVoiceButton(recording: Boolean) {
        bind.btnIndoorVoice.setBackgroundResource(if (recording) R.drawable.bg_btn_recording else R.drawable.bg_btn_outline)
        bind.btnIndoorVoice.contentDescription = getString(if (recording) R.string.cd_agent_voice_btn_recording else R.string.cd_agent_voice_btn)
        if (recording) bind.root.announceA11y(getString(R.string.agent_voice_listening))
    }

    private fun handleIndoorVoiceError(reason: VoiceErrorReason) {
        updateIndoorVoiceButton(recording = false)
        val message = when (reason) {
            VoiceErrorReason.PERMISSION_DENIED -> getString(R.string.agent_voice_error_permission_denied)
            VoiceErrorReason.NO_SPEECH -> getString(R.string.agent_voice_error_no_speech)
            VoiceErrorReason.CONNECTION_FAILED -> getString(R.string.agent_voice_error_connection_failed)
            VoiceErrorReason.RECORDING_FAILED -> getString(R.string.agent_voice_error_recording_failed)
        }
        bind.root.announceA11y(message)
        ToastUtil.showShort(message)
        TtsUtils.speak(message)
    }

    /** 仅在用户手动点击室内"结束导航"后调用：中止机器狗当前任务，推进到计划下一阶段 */
    private fun finishIndoorPhase() {
        NavigationArchive.event("user.action", NavigationArchive.json("action", "end_indoor_phase"))
        RobotConnectionManager.cancelIndoorInstruction()
        NavigationPlanManager.advanceToNextPhase()
        updateArchiveStatus()
    }

    /** 进入室外阶段：清空上一次残留的路线/导航状态，展示路线选择分组，用 LLM 解析出的目的地预填
     * 目的地框，并申请相机/定位权限。resetForRestart() 不会触发 onNavigationEnded，因此不会被
     * 误判为"用户点击了结束导航"而推进阶段。 */
    private fun enterOutdoorPhase(destination: String?) {
        outdoorController?.resetForRestart()
        outdoorNavigationActive.value = false
        showOutdoorSelectGroup()
        bind.etEnd.setText(destination.orEmpty())
        bind.tvStatus.text = ""
        bind.tvSuggestionStatus.text = ""
        bind.containerSuggestions.removeAllViews()
        ensureOutdoorPermissions()
    }

    private fun ensureOutdoorPermissions() {
        val controller = outdoorController ?: return
        val missing = mutableListOf<String>()
        if (!indoorPhaseActive.value && !controller.hasCameraPermission()) missing += Manifest.permission.CAMERA
        if (!controller.hasLocationPermission()) {
            missing += Manifest.permission.ACCESS_FINE_LOCATION
            missing += Manifest.permission.ACCESS_COARSE_LOCATION
        }
        if (missing.isNotEmpty()) permissionLauncher.launch(missing.toTypedArray())
    }

    private fun showOutdoorSelectGroup() {
        bind.groupOutdoorSelect.visibility = View.VISIBLE
        bind.groupOutdoorActive.visibility = View.GONE
        renderGlassesSingleFramePreview()
    }

    private fun showOutdoorActiveGroup() {
        bind.groupOutdoorSelect.visibility = View.GONE
        bind.groupOutdoorActive.visibility = View.VISIBLE
        renderGlassesSingleFramePreview()
    }

    private fun renderGlassesSingleFramePreview() {
        val visible = BuildConfig.DEBUG && !useD455f.value && bind.groupOutdoorActive.visibility != View.VISIBLE
        bind.switchGlassesLocalPreview.visibility = if (visible) View.VISIBLE else View.GONE
        bind.glassesLocalPreviewGroup.visibility =
            if (visible && bind.switchGlassesLocalPreview.isChecked) View.VISIBLE else View.GONE
    }

    private fun colorFor(level: GuidanceLevel): Int = ContextCompat.getColor(
        requireContext(),
        when (level) {
            GuidanceLevel.SAFE -> R.color.color_success
            GuidanceLevel.WARNING -> R.color.color_warning
            GuidanceLevel.DANGER -> R.color.color_danger
            GuidanceLevel.MUTED -> R.color.color_text_muted
        }
    )

    private fun renderSuggestions(suggestions: List<PlaceSuggestion>) {
        bind.containerSuggestions.removeAllViews()
        bind.tvSuggestionStatus.text = if (suggestions.isEmpty()) "" else getString(R.string.nav_suggestion_status_searching)
        suggestions.forEach { suggestion ->
            val row = TextView(context).apply {
                text = "${suggestion.name} · ${suggestion.address}（${suggestion.distanceMeters}m）"
                setTextColor(ContextCompat.getColor(requireContext(), R.color.color_text))
                textSize = 13f
                setBackgroundResource(R.drawable.bg_card)
                setPadding(
                    resources.getDimensionPixelSize(R.dimen.dp_12),
                    resources.getDimensionPixelSize(R.dimen.dp_10),
                    resources.getDimensionPixelSize(R.dimen.dp_12),
                    resources.getDimensionPixelSize(R.dimen.dp_10)
                )
                setOnClickListener {
                    bind.etEnd.setText(suggestion.name)
                    selectedArchiveDestination = suggestion
                    beginOutdoorNavigationRequest("destination_suggestion")
                    outdoorController?.selectSuggestion(suggestion)
                }
            }
            val params = android.widget.LinearLayout.LayoutParams(
                android.widget.LinearLayout.LayoutParams.MATCH_PARENT,
                android.widget.LinearLayout.LayoutParams.WRAP_CONTENT
            )
            params.topMargin = resources.getDimensionPixelSize(R.dimen.dp_6)
            row.layoutParams = params
            bind.containerSuggestions.addView(row)
            val target = runCatching { suggestion.shopTarget() }.getOrNull()
            if (target != null) {
                val actions = LinearLayout(requireContext()).apply { orientation = LinearLayout.HORIZONTAL }
                actions.addView(android.widget.Button(requireContext()).apply {
                    text = "录制店门10米路线"
                    setOnClickListener { openShop(target, true) }
                }, LinearLayout.LayoutParams(0, -2, 1f))
                actions.addView(android.widget.Button(requireContext()).apply {
                    text = "视觉导航到店门"
                    setOnClickListener { openShop(target, false) }
                }, LinearLayout.LayoutParams(0, -2, 1f))
                bind.containerSuggestions.addView(actions)
            }
        }
    }

    private fun amapPreferences() = requireContext().getSharedPreferences("outdoor_amap", android.content.Context.MODE_PRIVATE)

    private fun amapWebKey(): String = amapPreferences().getString("web_key", Constant.AMAP_KEY).orEmpty()

    private fun showAmapSettings() {
        if (routeRequestPending || outdoorNavigationActive.value ||
            NavigationPlanManager.state.value is NavigationPlanManager.PlanState.InProgress) {
            Toast.makeText(requireContext(), "请先结束当前导航任务", Toast.LENGTH_SHORT).show()
            return
        }
        val input = EditText(requireContext()).apply {
            hint = "高德 Web 服务 Key"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            setSingleLine(true)
            setText(amapWebKey())
        }
        androidx.appcompat.app.AlertDialog.Builder(requireContext())
            .setTitle("高德地图配置").setView(input).setNegativeButton("取消", null)
            .setPositiveButton("保存") { _, _ ->
                val key = input.text.toString().trim()
                amapPreferences().edit().putString("web_key", key).apply()
                outdoorController?.updateAmapWebKey(key)
                selectedArchiveDestination = null
                outdoorController?.searchDestination(bind.etEnd.text.toString())
            }.show()
    }

    private fun showVisionHintSettingsDialog() {
        val controller = outdoorController ?: return
        val current = controller.visionHintSettings()
        val density = resources.displayMetrics.density
        val padding = (20 * density).toInt()
        val container = LinearLayout(requireContext()).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(padding, padding / 2, padding, 0)
        }
        fun field(hint: String, value: String, password: Boolean = false) =
            EditText(requireContext()).apply {
                this.hint = hint
                setText(value)
                setSingleLine(true)
                if (password) {
                    inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                }
                container.addView(this)
            }
        val endpoint = field("HTTPS 兼容接口地址", current.endpoint)
        val key = field("API Key", current.key, password = true)
        val model = field("模型名称", current.model)

        androidx.appcompat.app.AlertDialog.Builder(requireContext())
            .setTitle("视觉提示设置")
            .setMessage("仅用于补充五方向物体描述，不参与导航方向、避障或安全决策。")
            .setView(container)
            .setNegativeButton("取消", null)
            .setPositiveButton("保存") { _, _ ->
                try {
                    controller.updateVisionHintSettings(
                        VisionHintSettings(
                            enabled = bind.switchVisionHints.isChecked,
                            key = key.text.toString(),
                            endpoint = endpoint.text.toString(),
                            model = model.text.toString()))
                } catch (error: IllegalArgumentException) {
                    Toast.makeText(
                        requireContext(),
                        error.message ?: "接口地址无效",
                        Toast.LENGTH_LONG).show()
                }
            }
            .show()
    }
    /** 仅在用户手动点击"结束导航"后调用：回到路线选择分组，推进到 LLM 计划的下一阶段 */
    private fun finishOutdoorPhase() {
        outdoorNavigationActive.value = false
        showOutdoorSelectGroup()
        NavigationPlanManager.advanceToNextPhase()
        updateArchiveStatus()
    }

    private inner class OutdoorListener : OutdoorNavController.Listener {
        override fun onCameraStatus(text: String) {
            bind.tvCameraStatus.text = text
            val deviceStatus = when {
                text.contains("已连接") || text.contains("运行中") -> "online"
                text.contains("已断开") || text.contains("未连接") -> "offline"
                else -> "error"
            }
            DeviceWatchClient.reportDeviceStatus(DeviceType.DEPTH_CAMERA,"深度相机",deviceStatus)
        }

        override fun onGuidanceChanged(text: String, level: GuidanceLevel) {
            val displayed = text.ifBlank { getString(R.string.nav_voice_placeholder) }
            val color = colorFor(level)
            if (bind.tvGuidance.text.toString() != displayed) bind.tvGuidance.text = displayed
            if (bind.tvGuidance.currentTextColor != color) bind.tvGuidance.setTextColor(color)
            if (bind.tvGlassesGuidance.text.toString() != text) bind.tvGlassesGuidance.text = text
            if (bind.tvGlassesGuidance.currentTextColor != color) bind.tvGlassesGuidance.setTextColor(color)
            bind.tvGlassesGuidance.visibility = if (text.isNotBlank() && !useD455f.value &&
                !outdoorNavigationActive.value && bind.switchGlassesObstaclePreview.isChecked) View.VISIBLE else View.GONE
            if (text.isBlank() && !useD455f.value && lastSpokenGuidance != null) {
                TtsUtils.stop()
                lastSpokenGuidance = null
            }
            // 内容不变时跳过播报：guidance 刷新频率很高，若每次都打断重播会导致语音持续被截断、
            // 一句话都念不完整。
            if (text.isNotBlank() && text != lastSpokenGuidance) {
                lastSpokenGuidance = text
                TtsUtils.speak(text, interrupt = true)
            }
        }

        override fun onDistances(left: String, center: String, right: String) {
            bind.tvDistanceLeft.text = left
            bind.tvDistanceCenter.text = center
            bind.tvDistanceRight.text = right
        }

        override fun onSemanticOverlay(text: String, level: GuidanceLevel) {
            bind.tvSemanticStatus.text = text
            bind.tvSemanticStatus.setTextColor(colorFor(level))
        }

        override fun onLocalPlanMetrics(text: String, level: GuidanceLevel) {
            bind.tvLocalPlanMetrics.text = text
            bind.tvLocalPlanMetrics.setTextColor(colorFor(level))
        }

        override fun onLocalPlan(plan: LocalPlanSnapshot) {
            if (outdoorNavigationActive.value && !useD455f.value && !indoorPhaseActive.value) {
                phoneStartupMapReady = plan.visualizationGrid?.any { row -> row.any { it >= 0 } } == true
                phoneStartupAligning = plan.waitingReason == "等待手机后摄方向对齐"
            }
            bind.tvLocalPlan.text = when {
                plan.waitingReason != null -> plan.waitingReason
                plan.blocked -> "局部规划：前方受阻"
                plan.planned && plan.success -> "局部规划：转向 %+.0f°".format(plan.steeringDegrees)
                plan.planned -> "局部规划：规划失败"
                else -> plan.waitingReason ?: "局部规划：等待中"
            }
            bind.localPlanView.setPlan(
                plan.visualizationGrid,
                plan.waitingReason,
                plan.cameraSeconds ?: Double.NaN,
                plan.captureElapsedMillis,
                plan.frameGeneration)
        }

        override fun onHeading(headingDegrees: Float, text: String) {
            bind.tvHeading.text = text
        }

        override fun onLocation(location: Location, text: String) {
            latestPhoneLocation = Location(location)
            bind.tvLocation.text = text
        }

        override fun onLocationStatus(text: String) {
            bind.tvLocationStatus.text = text
        }

        override fun onSuggestions(suggestions: List<PlaceSuggestion>) {
            renderSuggestions(suggestions)
        }

        override fun onRouteStatus(text: String) {
            bind.tvStatus.text = text
            if (routeRequestPending || outdoorNavigationActive.value) {
                NavigationArchive.event("navigation.route_status", NavigationArchive.json("text", text))
            }
        }

        override fun onNavigationStartFailed(reason: String) {
            routeRequestPending = false
            NavigationArchive.event("navigation.start_failed", NavigationArchive.json(
                "reason", reason, "destination_input", bind.etEnd.text.toString(),
                "start_input", bind.etStart.text.toString(), "start_location", archiveStartLocation()))
            if (!NavigationPlanManager.archiveTaskActive()) finishSingleNavigationArchive("navigation_start_failed")
            outdoorNavigationActive.value = false
            showOutdoorSelectGroup()
            updateArchiveStatus()
        }

        override fun onNavigationStatus(text: String, visible: Boolean) {
            bind.tvNavStatus.text = text
            bind.tvNavStatus.visibility = if (visible) View.VISIBLE else View.GONE
        }

        override fun onFrameStatus(text: String) {
            bind.tvFrameStatus.text = text
        }

        override fun onCalibrationStatus(text: String, calibrated: Boolean, recalibrationRequired: Boolean) {
            bind.tvCalibrationStatus.text = text
            bind.tvCalibrationStatus.setTextColor(colorFor(
                if (calibrated) GuidanceLevel.SAFE else GuidanceLevel.MUTED))
            val showManual = useD455f.value && recalibrationRequired
            bind.btnCalibrateHeading.visibility = if (showManual) View.VISIBLE else View.GONE
            bind.btnCalibrateHeading.isEnabled = showManual
            bind.btnCalibrateHeading.alpha = if (showManual) 1f else 0.5f
        }

        override fun onNavigationStarted() {
            // Normal path already began on the user's start action, before planning.
            if (NavigationArchive.activeSessionId() == null) beginOutdoorNavigationRequest("navigation_started_callback")
            routeRequestPending = false
            NavigationRecording.selectCamera(outdoorCameraSource())
            NavigationArchive.event("navigation.started", NavigationArchive.json(
                "mode", "outdoor", "camera_source", outdoorCameraSource(), "destination", bind.etEnd.text.toString()
            ))
            updateArchiveStatus()
            outdoorNavigationActive.value = true
            refreshPhoneStartup()
            lastSpokenGuidance = null
            showOutdoorActiveGroup()
            val scroll = bind.sv
            val guidance = bind.tvGuidance
            scroll.post {
                if (guidance.isAttachedToWindow && outdoorNavigationActive.value) {
                    val area = android.graphics.Rect(0, 0, guidance.width, guidance.height)
                    scroll.offsetDescendantRectToMyCoords(guidance, area)
                    scroll.smoothScrollTo(0, area.top - scroll.paddingTop)
                }
            }
        }

        override fun onNavigationEnded() {
            NavigationArchive.event("navigation.ended", NavigationArchive.json("mode", "outdoor"))
            finishSingleNavigationArchive("navigation_ended")
            finishOutdoorPhase()
            refreshPhoneStartup()
        }

        override fun onDestinationApproach(remainingMeters: Double, accuracyMeters: Float): Boolean {
            val fix = latestPhoneLocation ?: return false
            val age = (SystemClock.elapsedRealtimeNanos() - fix.elapsedRealtimeNanos) / 1_000_000L
            if (!remainingMeters.isFinite() || remainingMeters !in 0.0..12.0 ||
                !fix.hasAccuracy() || !accuracyMeters.isFinite() || accuracyMeters > 15 ||
                age !in 0L..10_000L) return false
            return handOffToShop()
        }

        /** 到达附近时，有本店路线则交给视觉模块；否则保留原到达提示。 */
        override fun onArrived() {
            NavigationArchive.event("navigation.arrived", NavigationArchive.json("mode", "outdoor"))
            bind.tvNavStatus.text = getString(R.string.nav_arrived_toast)
            bind.tvNavStatus.visibility = View.VISIBLE
            TtsUtils.speak(getString(R.string.nav_arrived_toast))
            handOffToShop()
        }

        override fun onDepthPreview(bitmap: android.graphics.Bitmap?) {
            bind.ivDepthPreview.setImageBitmap(bitmap)
        }

        override fun onColorPreview(bitmap: android.graphics.Bitmap?) {
            bind.ivColorPreview.setImageBitmap(bitmap)
            bitmap?.let { DeviceWatchClient.pushDeviceFrame(DeviceType.DEPTH_CAMERA, it) }
        }

        override fun onVinsStatus(text: String, level: GuidanceLevel) {
            bind.tvVinsStatus.visibility = if (useD455f.value) View.VISIBLE else View.GONE
            bind.tvVinsStatus.text = text
            bind.tvVinsStatus.setTextColor(colorFor(level))
        }

        override fun onVisionHints(primary: String, diagnostic: String, enabled: Boolean) {
            bind.switchVisionHints.isChecked = enabled
            bind.tvVisionHints.text = primary.ifBlank {
                "左侧：无\n左前方：无\n正前方：无\n右前方：无\n右侧：无"
            }
            bind.tvVisionDiagnostic.text = diagnostic
        }
    }
}
