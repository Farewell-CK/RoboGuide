package com.seaway.guideassistant.naviindoor

import android.graphics.BitmapFactory
import android.graphics.Color
import android.os.SystemClock
import android.view.View
import android.view.Gravity
import android.view.WindowManager
import android.widget.*
import androidx.appcompat.app.AlertDialog
import com.seaway.guideassistant.naviindoor.core.*
import com.seaway.guideassistant.naviindoor.data.*
import com.seaway.guideassistant.naviindoor.runtime.MatchComparison
import java.util.UUID

internal fun NativeIndoorActivity.showLocalization() {
    screen("室内导航 · 定位", immersive = true) { selectedMap?.let { showMap(it.id) } ?: showMaps() }
    navigationDiagnostics()
    val token = gate.generation
    val mapNodes = nodes.toList()
    val startup = IndoorStartupSession()
    if (profile == null) return showHome()
    resumeLive = { showLocalization() }
    window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    guidanceText = body.label("正在读取本地图的定位资料。", 23f)
    val timing = body.label("正在获取定位画面。", 13f)
    headingText = body.label("等待罗盘", 14f)
    debugText = body.label("", 13f).apply { visibility = View.GONE }
    speech.speak("开始定位，请先停留，将镜头对准录制点附近的门和标识，保持稳定。", force = true)
    body.button("取消定位", NaviStyle.RED, outlined = true) { selectedMap?.let { showMap(it.id) } ?: showMaps() }
    work("读取本地图定位参考…", { api.references(mapNodes) }) { references ->
        if (references.isEmpty()) { status.text = "该地图尚无可用定位参考，请先采集起终点参考画面。"; return@work }
        preview {
            fun next() {
                if (!gate.accepts(token) || isFinishing || frameBusy) return
                frameBusy = true
                guidanceText?.text = "正在识别当前位置，请先停留并保持镜头稳定。"
                camera.takeNavigation({ frame ->
                    if (!gate.accepts(token)) return@takeNavigation
                    val capture = LocalizationMotion(frame.capturedAt, sensors.steps, sensors.heading, camera.vio.observation(frame.capturedAt))
                    io.execute {
                        if (!gate.accepts(token)) return@execute
                        val started = SystemClock.elapsedRealtime()
                        val result = runCatching { api.encode(prepareImage(frame.upright, 960), localization = true) }
                        val apiMs = SystemClock.elapsedRealtime() - started
                        runOnUiThread {
                            if (!gate.accepts(token)) return@runOnUiThread
                            frameBusy = false
                            var retryDelay = 400L
                            result.fold({ embedding ->
                                val current = LocalizationMotion(SystemClock.elapsedRealtime(), sensors.steps, sensors.heading, camera.vio.status())
                                val update = startup.observe(embedding, references, emptyMap(), capture, current)
                                val ranked = rankLocations(embedding, references)
                                val best = ranked.firstOrNull()
                                diagnostic("localization", mapOf("request_ms" to update.elapsedMs, "api_ms" to apiMs,
                                    "state" to update.state.name, "stationary_extension" to update.stationaryExtension,
                                    "confirmations" to update.confirmations,
                                    "candidates" to ranked.map { mapOf("node" to it.reference.nodeId, "name" to it.reference.name, "score" to it.score) }))
                                fun seconds(ms: Long) = "%.1f".format(ms / 1000.0)
                                timing.text = "画面分析 " + seconds(apiMs) + "秒"
                                debugText?.text = ranked.joinToString("\n") { it.reference.name + "：" + "%.3f".format(it.score) }
                                when (update.state) {
                                    StartupState.located -> { showLocalized(update.candidates); return@runOnUiThread }
                                    StartupState.preparing -> Unit
                                    StartupState.confirming -> {
                                        guidanceText?.text = "正在确认“" + update.best!!.reference.name + "” " + update.confirmations + "/" + update.required
                                        status.text = "已匹配到附近地点，请继续停留，等待下一张画面确认。"
                                    }
                                    StartupState.ambiguous -> {
                                        guidanceText?.text = "多个地点画面相似，请换个方向后保持稳定。"
                                        status.text = "请让门牌或明显标识进入画面，再停留等待识别。"
                                    }
                                    StartupState.slow -> {
                                        guidanceText?.text = "本次用时 " + seconds(update.elapsedMs) + "秒，正在重新取景。"
                                        status.text = "暂不能确认旧画面仍对应当前位置，请先停留并保持镜头稳定。"
                                    }
                                    StartupState.moved -> {
                                        guidanceText?.text = "识别期间位置或朝向发生变化，正在重新取景。"
                                        status.text = "请先停下，再将镜头朝前保持稳定。"
                                    }
                                    StartupState.searching -> {
                                        guidanceText?.text = "尚未确认当前位置，请对准录制点附近的门和标识。"
                                        status.text = best?.let { "当前最相似地点：" + it.reference.name + " · 相似度 " + "%.3f".format(it.score) + "，正在等待稳定匹配。" }
                                            ?: "请换一个方向后保持镜头稳定。"
                                    }
                                }
                            }, { error ->
                                startup.interrupt(); retryDelay = 1500
                                guidanceText?.text = "定位处理未完成，正在自动重试。"
                                status.text = errorText(error)
                            })
                            handler.postDelayed({ next() }, retryDelay)
                        }
                    }
                }, { error ->
                    if (gate.accepts(token)) { frameBusy = false; startup.interrupt(); status.text = errorText(error); handler.postDelayed({ next() }, 1500) }
                })
            }
            next()
        }
    }
}

private fun NativeIndoorActivity.showLocalized(candidates: List<LocationCandidate>) {
    screen("确认定位结果") { showLocalization() }
    val winner = candidates.first()
    val resultCard = body.card()
    resultCard.label("已识别当前位置", 16f).setTextColor(NaviStyle.GREEN)
    resultCard.label(winner.reference.name, 26f)
    resultCard.label("匹配度 " + "%.3f".format(winner.score) + "，请确认是否与实际位置一致。", 15f)
    speech.speak("识别到" + winner.reference.name + "，请确认当前位置。", force = true)
    fun accept(candidate: LocationCandidate) {
        currentNode = nodes.firstOrNull { it.id == candidate.reference.nodeId }
        if (currentNode == null) { message("该定位点不在当前地图，请重新定位。"); return }
        showDestinations()
    }
    body.button("当前位置正确，选择目的地", NaviStyle.GREEN) { accept(winner) }
    body.button("查看参考图片", NaviStyle.BLUE, outlined = true) {
        work("读取录制参考图片…", {
            runCatching { api.referenceImage(winner.reference.id) }.getOrElse { error ->
                val missingObject = error is ApiFailure && (error.status == 404 ||
                    (error.status == 400 && error.message.orEmpty().contains("Object not found", ignoreCase = true)))
                if (!missingObject) throw error
                api.referenceImage(winner.reference.nodeId)
            }
        }) { bytes ->
            val bitmap = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
            val image = ImageView(this).apply { setImageBitmap(bitmap); adjustViewBounds = true; contentDescription = "定位点参考照片" }
            AlertDialog.Builder(this).setTitle(winner.reference.name).setView(image).setPositiveButton("关闭", null).show()
        }
    }
    candidates.drop(1).filter { it.score > .5 }.forEach { candidate ->
        body.button("实际在“" + candidate.reference.name + "”（" + "%.3f".format(candidate.score) + "）") { accept(candidate) }
    }
    body.button("重新定位", NaviStyle.BLUE, outlined = true) { showLocalization() }
}

internal fun NativeIndoorActivity.showDestinations() {
    val origin = currentNode ?: return showLocalization()
    screen("选择目的地") { selectedMap?.let { showMap(it.id) } ?: showMaps() }
    body.card().label("当前位置：" + origin.name, 20f)
    body.label("请选择目的地", 22f)
    val routes = nodes.filter { it.id != origin.id }.mapNotNull { destination -> planRoute(paths, origin.id, destination.id)?.let { destination to it } }
    if (routes.isEmpty()) body.label("此点位没有可用的出发路线，请先录制相应方向的路线。")
    routes.forEach { (destination, path) ->
        body.button(destination.name + " · " + path.waypoints.size + " 个参考点", NaviStyle.GREEN) {
            navigationBaseSteps = sensors.steps
            val session = NavigationSession(referenceAreas(path), destination.name)
            showNavigation(session)
        }
    }
    body.button("重新定位", NaviStyle.BLUE, outlined = true) { showLocalization() }
}

internal fun NativeIndoorActivity.showNavigation(session: NavigationSession) {
    val user = profile ?: return showHome()
    fun stopNavigation() {
        confirm("结束本次导航", "结束后可重新定位或选择目的地。") { session.stop(); showDestinations() }
    }
    screen("室内导航", immersive = true, routeOverlay = true) { stopNavigation() }
    navigationDiagnostics()
    navigation = session
    resumeLive = { showNavigation(session) }
    val token = gate.generation
    var lastEvidenceAt = SystemClock.elapsedRealtime()
    var staleShown = false
    var consecutiveBusyFrames = 0
    fun showLost(text: String) {
        session.interrupt()
        guidanceText?.text = if (consecutiveBusyFrames > 0) "请停下，识别服务忙" else "请停下，正在定位"
        navigationDetail?.text = text
        lastNavigationPrompt = guidanceText?.text?.toString().orEmpty()
        if (!staleShown) speech.navigation(lastNavigationPrompt)
        staleShown = true
    }
    window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    body.label("前往 " + session.destination, 14f).setTextColor(0xFFCFD8DC.toInt())
    guidanceText = body.label(if (session.phase == NavigationPhase.orienting) "对齐出发方向" else "正在定位", 28f).apply {
        setTypeface(typeface, android.graphics.Typeface.BOLD)
        setTextIsSelectable(false)
    }
    guidanceText?.accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
    arrowText = TextView(this).apply {
        text = "↑"; textSize = 82f; gravity = Gravity.CENTER; setTextColor(0xFF42A5F5.toInt())
        background = NaviStyle.shape(this@showNavigation, 0x88000000.toInt(), 100, 0xCCFFFFFF.toInt())
        contentDescription = "目标方向"
        visibility = if (session.phase == NavigationPhase.orienting) View.VISIBLE else View.GONE
    }.also { arrow -> cameraOverlay?.addView(arrow, FrameLayout.LayoutParams(dp(152), dp(152), Gravity.TOP or Gravity.CENTER_HORIZONTAL).apply { topMargin = dp(88) }) }
    val details = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL; tag = NaviStyle.DARK_PANEL; visibility = View.GONE
    }.also { body.addView(it); navigationDebugPanel = it }
    navigationDetail = details.label(when {
        session.phase == NavigationPhase.orienting -> "请对齐出发方向。"
        session.captureMode == RouteCaptureMode.flutterMedium -> "正在使用旧版相机格式识别参考点…"
        else -> "正在识别下一参考点…"
    }, 14f)
    headingText = details.label("等待方向信息", 12f).apply {
        visibility = if (session.phase == NavigationPhase.orienting) View.VISIBLE else View.GONE
        setTextColor(0xFFBDBDBD.toInt())
    }
    val vioStatus = details.label("移动感知：正在准备", 12f).apply { setTextColor(0xFFBDBDBD.toInt()) }
    val total = session.path.waypoints.size
    progressText = details.label("路线跟踪 " + session.target + " / " + total + " · " + (session.target * 100 / total) + "%", 14f)
        .apply { setTextColor(0xFFBDBDBD.toInt()) }
    nextReferenceText = details.label("下一参考点：第 " + (session.target + 1).coerceAtMost(total) + " 个", 13f)
        .apply { setTextColor(0xFFBDBDBD.toInt()) }
    routeProgress = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
        max = 100; progress = session.target * 100 / session.path.waypoints.size.coerceAtLeast(1)
        progressTintList = android.content.res.ColorStateList.valueOf(Color.WHITE)
        progressBackgroundTintList = android.content.res.ColorStateList.valueOf(0xFF757575.toInt())
        contentDescription = "路线识别进度"
    }.also { details.addView(it, LinearLayout.LayoutParams(-1, dp(4)).apply { topMargin = dp(3); bottomMargin = dp(6) }) }
    obstacleText = body.label("", 14f).apply { visibility = View.GONE }
    debugText = details.label("正在准备相机…", 13f)
    val comparison = MatchComparison(this, dark = true).also { details.addView(it) }
    details.addView(CheckBox(this).apply {
        text = "显示匹配画面对照"; setTextColor(Color.WHITE)
        setOnCheckedChangeListener { _, checked -> comparison.visibility = if (checked) View.VISIBLE else View.GONE; if (!checked) comparison.clear() }
    })
    val footer = requireNotNull(navigationFooter)
    fun actionButton(label: String, colour: Int, icon: Int?, click: () -> Unit) =
        androidx.appcompat.widget.AppCompatButton(this).apply {
            text = label; textSize = 14f; isAllCaps = false; setTextColor(Color.WHITE)
            backgroundTintList = null; background = NaviStyle.shape(this@showNavigation, colour, 12)
            setPadding(dp(8), 0, dp(8), 0); minimumHeight = dp(48); stateListAnimator = null
            icon?.let { setCompoundDrawablesRelativeWithIntrinsicBounds(it, 0, 0, 0) }
            safeClick(click)
        }
    footer.addView(actionButton("重新定位", NaviStyle.BLUE, R.drawable.ic_navi_refresh) {
        if (session.phase == NavigationPhase.navigating) {
            session.confirmPosition(); showNavigation(session)
        } else message("请先对齐出发方向")
    }, LinearLayout.LayoutParams(0, dp(48), 1f).apply { marginEnd = dp(6) })
    footer.addView(actionButton("停止导航", 0xFFF44336.toInt(), null) { stopNavigation() },
        LinearLayout.LayoutParams(0, dp(48), 1f).apply { marginStart = dp(6) })
    val referencePhotos = IndoorReferenceStore(filesDir, api.connection.database, user.id)
    val missingPhotos = mutableSetOf<String>()
    var fetchingPhoto: String? = null
    var shownPhoto: String? = null
    var shownFrame: ByteArray? = null
    var shownTitle = ""
    fun showRouteComparison(frame: ByteArray, point: Waypoint, title: String) {
        if (comparison.visibility != View.VISIBLE) return
        shownPhoto = point.id; shownFrame = frame; shownTitle = title
        val cached = runCatching { referencePhotos.read(point.id) }.getOrNull()
        comparison.show(frame, cached, title)
        if (cached != null || fetchingPhoto != null || point.id in missingPhotos) return
        fetchingPhoto = point.id
        referenceWorker.execute {
            val result = runCatching { api.referenceImage(point.id, preparing = true) }
            result.getOrNull()?.let { runCatching { referencePhotos.save(point.id, it) } }
            runOnUiThread {
                if (!gate.accepts(token)) return@runOnUiThread
                fetchingPhoto = null
                if (result.isFailure) missingPhotos.add(point.id)
                if (shownPhoto == point.id) comparison.show(shownFrame, result.getOrNull(), shownTitle)
            }
        }
    }
    preview(offerStepPermission = false, legacyCapture = session.captureMode == RouteCaptureMode.flutterMedium) {
        fun next() {
            if (!gate.accepts(token) || session.phase == NavigationPhase.arrived || session.phase == NavigationPhase.stopped) return
            if (obstacleBusy) {
                handler.postDelayed({ next() }, 100)
                return
            }
            if (session.phase == NavigationPhase.orienting) {
                renderNavigation(session.orient(sensors.heading)); handler.postDelayed({ next() }, 800); return
            }
            val target = session.target
            camera.takeNavigation({ frame ->
                if (!gate.accepts(token)) return@takeNavigation
                val capturedAt = frame.capturedAt
                val heading = sensors.heading
                val movement = (sensors.steps - navigationBaseSteps).coerceAtLeast(0)
                if (frameBusy || target != session.target) {
                    handler.postDelayed({ next() }, 100)
                    return@takeNavigation
                }
                frameBusy = true
                io.execute {
                    if (!gate.accepts(token)) return@execute
                    val requestStart = SystemClock.elapsedRealtime()
                    val result = runCatching { api.encode(frame.matching) }
                    val encodeMs = SystemClock.elapsedRealtime() - requestStart
                    runOnUiThread {
                        if (!gate.accepts(token)) return@runOnUiThread
                        frameBusy = false
                        val elapsed = SystemClock.elapsedRealtime() - capturedAt
                        result.fold({ embedding ->
                            consecutiveBusyFrames = 0
                            if (elapsed > 3500) {
                                showLost("请停下｜画面结果已过期，正在重新识别。")
                                status.text = "画面更新较慢，正在重试"
                                diagnostic("route_expired", mapOf("request_ms" to elapsed, "encode_ms" to encodeMs))
                            } else {
                                val sample = camera.vio.navigationSample(capturedAt)
                                val vio = sample.observation
                                val update = session.observeRoute(embedding, capturedAt, movement, heading, vio)
                                lastEvidenceAt = capturedAt; staleShown = false
                                diagnostic("route_match", mapOf("target" to target, "forward_limit" to update.limit, "scores" to update.scores,
                                    "vio_state" to vio.state.name, "vio_reason" to sample.reason,
                                    "vio_latest_offset_ms" to sample.latestPoseOffsetMs, "step_source" to sensors.movementSource,
                                    "encode_ms" to encodeMs,
                                    "vio_position" to vio.position, "decision" to update.decision?.reason?.name, "request_ms" to elapsed, "heading" to heading, "movement" to movement,
                                    "guide_mode" to update.guideMode?.name, "guide_text" to update.text, "turn_ready" to update.turnReady,
                                    "turn_distance_m" to update.turnDistanceMeters, "motion" to update.motionDetail,
                                    "motion_supported_index" to update.motionSupportedIndex, "hypotheses" to update.hypotheses, "capture_mode" to session.captureMode.name, "width" to frame.width,
                                    "height" to frame.height, "exif_rotation" to frame.exifRotation))
                                debugText?.text = "参考范围 " + (target + 1) + "～" + (update.limit + 1) + "；单帧总计 " + elapsed + " ms\n" +
                                    (update.decision?.message ?: "") + "\n" + (target..update.limit).joinToString("；") { "第" + (it + 1) + "点 " + "%.3f".format(update.scores[it] ?: Double.NaN) }
                                status.text = ""
                                val compared = update.decision?.candidate ?: target
                                session.path.waypoints.getOrNull(compared)?.let {
                                    showRouteComparison(frame.matching, it, "本次比对区域 " + (compared + 1))
                                }
                                renderNavigation(update, compared)
                                if (session.tryLegacyCapture(update)) {
                                    diagnostic("route_capture_mode_changed", mapOf("mode" to session.captureMode.name, "reason" to "start_match_below_threshold"))
                                    showNavigation(session)
                                    message("首个参考点未达标，正在尝试旧版相机格式。")
                                }
                            }
                        }, { error ->
                            val http = (error as? ApiFailure)?.status
                            diagnostic("route_request_failed", mapOf("http" to http, "phase" to "current_frame",
                                "request_ms" to elapsed, "encode_ms" to encodeMs, "error_type" to error.javaClass.simpleName))
                            if (http == 429) {
                                consecutiveBusyFrames++
                                status.text = "识别服务忙，正在重试"
                            } else {
                                consecutiveBusyFrames = 0
                                status.text = errorText(error)
                                showLost("请停下｜导航识别未完成，等待连接恢复。")
                            }
                        })
                        if (!gate.accepts(token) || session.phase != NavigationPhase.navigating) return@runOnUiThread
                        if (consecutiveBusyFrames > 0) {
                            val delay = (350L * consecutiveBusyFrames.coerceAtMost(4))
                            handler.postDelayed({ next() }, delay)
                        } else {
                            submitObstacle(frame.upright, capturedAt, token) {
                                if (gate.accepts(token)) handler.postDelayed({ next() }, 100)
                            }
                        }
                    }
                }
            }, { error ->
                if (gate.accepts(token)) { status.text = errorText(error); handler.postDelayed({ next() }, 1500) }
            })
        }
        next()
    }
    fun expire() {
        if (!gate.accepts(token)) return
        if (session.phase == NavigationPhase.navigating && !staleShown && SystemClock.elapsedRealtime() - lastEvidenceAt > 4000)
            showLost("请停下｜画面结果尚未更新，等待识别恢复后再继续。")
        vioStatus.text = camera.vio.status().description
        if (obstacleLastAt != 0L && SystemClock.elapsedRealtime() - obstacleLastAt > 3000) {
            obstacleLastAt = 0; obstacleConfirmation.clear()
            obstacleText?.text = "障碍提醒暂未更新"
            obstacleText?.visibility = View.VISIBLE
        }
        handler.postDelayed({ expire() }, 250)
    }
    expire()
    updateHeading()
}

internal fun NativeIndoorActivity.renderNavigation(update: NavigationUpdate, observedTarget: Int? = null) {
    if (update.phase == NavigationPhase.arrived) { showArrival(); return }
    val session = navigation ?: return
    guidanceText?.text = update.text
    val orienting = update.phase == NavigationPhase.orienting
    headingText?.visibility = if (orienting) View.VISIBLE else View.GONE
    arrowText?.visibility = if (orienting) View.VISIBLE else View.GONE
    navigationDetail?.text = if (update.localEvidence != null) {
        val index = update.decision?.candidate ?: observedTarget ?: session.target
        val local = update.localEvidence[index]
        update.text + "\n比对区域 " + (index + 1) + " · 相似度 " + "%.3f".format(update.scores[index] ?: 0.0) +
            " / 门槛 " + "%.2f".format(visualWaypointThreshold(session.path.waypoints, index.coerceAtMost(session.path.waypoints.lastIndex))) +
            (local?.let { "\n背景诊断：" + it.state.name + " · " + it.inliers + "/" + it.matches } ?: "") +
            "\n位置候选（相对权重）：" + update.hypotheses.take(3).joinToString(" / ") { "区域" + (it.index + 1) + " " + "%.0f%%".format(it.weight * 100) } +
            "\n判定：" + (if (update.decision?.reason == MatchReason.waitingMovement)
                "画面已匹配，尚缺本段位移证据" else update.decision?.reason?.name) +
            (update.motionDetail?.let { detail ->
                fun meters(value: Double?) = value?.let { "%.2f 米".format(it) } ?: "—"
                "\n本段前移 " + meters(detail.forwardMeters) + " / 参考 " + meters(detail.requiredLegMeters) +
                    " · 新增 " + detail.newSteps + " 步 · " + detail.evidence.name +
                    (update.turnDistanceMeters?.let { "\n距转弯约 " + meters(it) } ?: "")
            } ?: "") +
            (if (update.motionSupportedIndex != null) "\n已结合画面和移动证据推进" else "")
    } else if (observedTarget != null && observedTarget in session.path.waypoints.indices) {
        val score = update.scores[observedTarget]?.takeIf(Double::isFinite)?.let { "%.3f".format(it) } ?: "—"
        "参考范围 " + (observedTarget + 1) + " ～ " + (update.limit + 1) + "：" +
            (update.decision?.message ?: update.text).replace("我已到位，重新识别", "确认已到达此处，重新识别") +
            "\n当前点 " + score + " / 门槛 " + "%.2f".format(waypointThreshold(session.path.waypoints, observedTarget))
    } else update.text
    val total = session.path.waypoints.size
    progressText?.text = "路线跟踪 " + update.accepted + " / " + total + " · " + (update.accepted * 100 / total) + "%"
    nextReferenceText?.text = "下一参考点：第 " + (update.target + 1).coerceAtMost(total) + " 个"
    routeProgress?.progress = update.accepted * 100 / total
    lastNavigationPrompt = update.text
    speech.navigation(update.text)
}
private fun NativeIndoorActivity.showArrival() {
    val destinationId = navigation?.path?.endId
    val destinationName = navigation?.destination.orEmpty()
    screen("已到达目的地", colour = NaviStyle.GREEN) { selectedMap?.let { showMap(it.id) } ?: showMaps() }
    currentNode = nodes.firstOrNull { it.id == destinationId }
    body.label("✓", 84f).apply { gravity = Gravity.CENTER; setTextColor(NaviStyle.GREEN); setTextIsSelectable(false) }
    body.label("到达目的地", 27f).gravity = Gravity.CENTER
    body.label(destinationName).gravity = Gravity.CENTER
    body.button("选择下一个目的地") { showDestinations() }
    body.button("返回地图", NaviStyle.GREEN) { selectedMap?.let { showMap(it.id) } ?: showMaps() }
    body.button("复制诊断记录", NaviStyle.TEAL, outlined = true) { copyDiagnostics() }
    speech.navigation("到达目的地")
}

private fun NativeIndoorActivity.navigationDiagnostics() {
    toolbarAction("定位与路线诊断", R.drawable.ic_navi_diagnostics) {
        val labels = mutableListOf(if ((navigationDebugPanel ?: debugText)?.visibility == View.VISIBLE) "隐藏实时诊断" else "显示实时诊断", "复制诊断记录")
        val actions = mutableListOf<() -> Unit>({ (navigationDebugPanel ?: debugText)?.let { it.visibility = if (it.visibility == View.VISIBLE) View.GONE else View.VISIBLE } }, { copyDiagnostics() })
        if (navigation != null) {
            labels.add("重播当前提示")
            actions.add { speech.speak(lastNavigationPrompt.ifBlank { navigation?.guidance().orEmpty() }, force = true) }
            labels.add(if (obstacleEnabled) "关闭室内障碍提醒" else "开启室内障碍提醒")
            actions.add {
                obstacleEnabled = !obstacleEnabled
                obstacleEpoch++; obstacleConfirmation.clear(); obstacleLastAt = 0
                obstacleText?.text = if (obstacleEnabled) "障碍提醒：等待更新" else "障碍提醒已关闭"
                obstacleText?.visibility = View.VISIBLE
            }
            labels.add("回起点重启")
            actions.add {
                navigation?.let { session ->
                    confirm("回起点重启", "请先返回路线起点，再确认重新开始。") {
                        session.stop(); navigationBaseSteps = sensors.steps
                        showNavigation(NavigationSession(session.path, session.destination))
                    }
                }
            }
            labels.add("允许计步（可选）")
            actions.add { requestStepPermission() }
            navigation?.takeIf { it.target == 0 }?.let { session ->
                val alternative = if (session.captureMode == RouteCaptureMode.native) RouteCaptureMode.flutterMedium else RouteCaptureMode.native
                labels.add(if (alternative == RouteCaptureMode.flutterMedium) "切换到旧版相机格式" else "切换到原生相机格式")
                actions.add {
                    if (navigation === session && session.target == 0) {
                        session.useCaptureMode(alternative)
                        diagnostic("route_capture_mode_changed", mapOf("mode" to alternative.name, "reason" to "manual"))
                        showNavigation(session)
                    }
                }
            }
        }
        AlertDialog.Builder(this).setTitle("导航诊断").setItems(labels.toTypedArray()) { _, which -> actions[which]() }
            .setNegativeButton("关闭", null).show()
    }
}

private fun NativeIndoorActivity.submitObstacle(bytes: ByteArray, capturedAt: Long, token: Int, complete: () -> Unit) {
    if (!obstacleEnabled || obstacleBusy || SystemClock.elapsedRealtime() - capturedAt >= 2500) {
        complete()
        return
    }
    obstacleBusy = true
    val epoch = obstacleEpoch
    val id = UUID.randomUUID().toString()
    obstacleWorker.execute {
        val result = runCatching { api.obstacle(bytes, id) }
        runOnUiThread {
            obstacleBusy = false
            complete()
            if (!gate.accepts(token) || epoch != obstacleEpoch || !obstacleEnabled) return@runOnUiThread
            if (SystemClock.elapsedRealtime() - capturedAt > 3000) {
                obstacleConfirmation.clear(); obstacleText?.text = "障碍提醒暂未更新"; obstacleText?.visibility = View.VISIBLE; return@runOnUiThread
            }
            result.fold({ observation ->
                val confirmed = obstacleConfirmation.update(observation.detections, capturedAt)
                obstacleLastAt = capturedAt
                val text = confirmed.firstOrNull()?.message ?: if (observation.detections.isNotEmpty()) "疑似障碍确认1/2，请留意实际环境。" else observation.message
                obstacleText?.text = text
                obstacleText?.visibility = if (observation.detections.isNotEmpty()) View.VISIBLE else View.GONE
                obstacleText?.setTextColor(if (confirmed.isNotEmpty()) 0xFFFFB74D.toInt() else 0xFFCFD8DC.toInt())
                diagnostic("obstacle", mapOf("frame_id" to id, "message" to text, "detections" to observation.detections, "inference_ms" to observation.inferenceMs))
                if (confirmed.isNotEmpty()) speech.speak(text, obstacle = true)
            }, { error ->
                val http = (error as? ApiFailure)?.status
                diagnostic("obstacle_request_failed", mapOf("http" to http, "error_type" to error.javaClass.simpleName))
                if (http == 429) return@fold
                obstacleConfirmation.clear(); obstacleLastAt = 0
                obstacleText?.text = "障碍提醒暂不可用"
                obstacleText?.visibility = View.VISIBLE
            })
        }
    }
}
