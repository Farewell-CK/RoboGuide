package com.seaway.guideassistant.naviindoor

import android.os.SystemClock
import android.view.WindowManager
import android.widget.*
import com.seaway.guideassistant.naviindoor.core.*
import com.seaway.guideassistant.naviindoor.data.*
import java.io.File
import androidx.appcompat.app.AlertDialog
import com.seaway.guideassistant.naviindoor.runtime.frameFingerprint
import android.view.View
import java.util.concurrent.CancellationException

internal fun NativeIndoorActivity.chooseRecording() {
    val user = profile ?: return showHome()
    require(user.admin)
    if (nodes.size < 2) { message("请先在地图上添加至少两个地点。"); return }
    screen("录制路线") { selectedMap?.let { showMap(it.id) } ?: showMaps() }
    body.label("选择起点与终点；录制方向需要与实际导航方向一致。")
    fun selector(title: String): Spinner {
        body.label(title)
        return Spinner(this).apply { adapter = ArrayAdapter(this@chooseRecording, android.R.layout.simple_spinner_dropdown_item, nodes.map { it.name }) }.also { body.addView(it) }
    }
    val start = selector("起点")
    val end = selector("终点").apply { setSelection(1) }
    body.button("新建录制草稿") {
        val from = nodes[start.selectedItemPosition]; val to = nodes[end.selectedItemPosition]
        require(from.id != to.id) { "起点与终点不能相同" }
        ask("路线名称", from.name + " → " + to.name) { name ->
            val created = RouteDraft.create(draftRoot, name, from.id, to.id, user, api.connection.database, featureProfile = "static-local-v2")
            showRecording(created)
        }
    }
}

internal fun NativeIndoorActivity.showRecording(routeDraft: RouteDraft) {
    screen("路线录制：" + routeDraft.manifest.name) {
        confirm("保留草稿并返回", "已采集的画面保存在本机，之后可继续录制或上传。") { showDrafts() }
    }
    draft = routeDraft
    resumeLive = { showRecording(routeDraft) }
    val token = gate.generation
    window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    body.label("起点开始录制 → 沿路线行走 → 拐角采集三张 → 到终点保存 → 生成并上传导航路线。")
    body.label("拍摄前方的门、墙和标识，避免只拍地面。点拐角按钮会自动暂停，三张拍完后自动恢复原来的录制状态。", 15f)
    headingText = body.label("等待罗盘", 14f)
    val count = body.label("已采集 " + routeDraft.manifest.samples.size + " 个点", 23f)
    var pendingTurn: Turn? = null
    var savePending = false
    var cornerActive = false
    val capturePolicy = OutdoorCapturePolicy()
    fun sample(turn: Turn? = null, automatic: Boolean = false, complete: (() -> Unit)? = null) {
        if (!gate.accepts(token) || frameBusy || savePending || busy || cornerActive) return
        val heading = sensors.heading
        if (heading == null) { status.text = "罗盘未就绪，请保持手机握法与导航时一致。"; return }
        frameBusy = true
        val capturedTurn = turn ?: pendingTurn
        camera.takeNavigation({ frame ->
            if (!gate.accepts(token)) return@takeNavigation
            savePending = true
            io.execute {
                val vio = camera.vio.observation(frame.capturedAt)
                val result = runCatching {
                    if (automatic && !capturePolicy.shouldSave(frame.capturedAt, heading, frameFingerprint(frame.upright), capturedTurn != null)) false
                    else {
                        routeDraft.append(frame.upright, heading, capturedTurn, sensors.steps, vio.position)
                        if (!automatic) { capturePolicy.reset(); capturePolicy.shouldSave(frame.capturedAt, heading, frameFingerprint(frame.upright), capturedTurn != null) }
                        true
                    }
                }
                runOnUiThread {
                    if (!gate.accepts(token)) return@runOnUiThread
                    frameBusy = false; savePending = false
                    result.fold({ saved ->
                        if (saved) pendingTurn = null
                        count.text = "已采集 " + routeDraft.manifest.samples.size + " 个点"
                        status.text = if (saved) "采样已保存到手机。" else "相似画面已忽略，正在继续录制。"
                        complete?.invoke()
                    }, { status.text = errorText(it); recording = false })
                }
            }
        }, { error -> if (gate.accepts(token)) { frameBusy = false; status.text = errorText(error) } })
    }
    preview {
        fun tick() {
            if (!gate.accepts(token)) return
            if (recording) sample(automatic = true)
            handler.postDelayed({ tick() }, 1000)
        }
        tick()
    }
    val toggle = body.button(if (routeDraft.manifest.samples.isEmpty()) "开始录制" else "继续录制") { }
    toggle.setOnClickListener {
        if (busy || cornerActive || frameBusy || savePending) return@setOnClickListener
        recording = !recording
        toggle.text = if (recording) "暂停录制" else "继续录制"
        status.text = if (recording) "正在录制，普通路段最短3秒，转弯最短1秒，相似画面自动忽略。" else "已暂停，草稿保留。"
        if (recording) { speech.speak("开始录制，请沿路线行走。", force = true); sample(automatic = true) }
    }
    fun corner(turn: Turn) {
        if (frameBusy || savePending || busy || cornerActive) { message("正在保存画面，请稍后再点拐角采集。"); return }
        val resumeRecording = recording
        recording = false; cornerActive = true; toggle.text = "继续录制"
        fun cancelCorner() { cornerActive = false; status.text = "拐角采集已取消，当前保持暂停，可点继续录制。" }
        val views = mutableListOf<RawView>()
        fun nextView() {
            if (!gate.accepts(token)) return
            val index = views.size
            val instructions = listOf("在拐角保持转弯前朝向，拍摄前方通道。", "停在拐角，缓慢转到中间角度后拍摄。", "转向完成后，沿新的通道朝前拍摄。")
            AlertDialog.Builder(this).setTitle("拐角视角 " + (index + 1) + "/3").setMessage(instructions[index])
                .setNegativeButton("取消") { _, _ -> cancelCorner() }.setOnCancelListener { cancelCorner() }.setPositiveButton("拍摄这个视角") { _, _ ->
                    val heading = sensors.heading
                    if (heading == null) { message("等待朝向恢复后重试"); nextView(); return@setPositiveButton }
                    frameBusy = true
                    camera.takeNavigation({ frame ->
                        if (!gate.accepts(token)) return@takeNavigation
                        val pose = camera.vio.observation(frame.capturedAt).position
                        val steps = sensors.steps
                        io.execute {
                            val result = runCatching {
                                if (index > 0) {
                                    val angle = relativeHeading(views.first().heading, heading)
                                    require(if (turn == Turn.left) angle <= -(if (index == 2) 35 else 12) else angle >= (if (index == 2) 35 else 12)) { "拍摄方向未到位，请按提示转向后重试" }
                                }
                                if (index < 2) {
                                    val id = java.util.UUID.randomUUID().toString(); val file = id + ".jpg"
                                    File(routeDraft.directory, file).writeBytes(frame.upright)
                                    RawView(id, file, heading)
                                } else {
                                    routeDraft.append(frame.upright, heading, turn, steps, pose, views.toList())
                                    capturePolicy.reset(); capturePolicy.shouldSave(frame.capturedAt, heading, frameFingerprint(frame.upright), true)
                                    null
                                }
                            }
                            runOnUiThread {
                                if (!gate.accepts(token)) return@runOnUiThread
                                frameBusy = false
                                result.fold({ view ->
                                    if (view != null) { views.add(view); nextView() }
                                    else {
                                        cornerActive = false; recording = resumeRecording
                                        toggle.text = if (recording) "暂停录制" else "继续录制"
                                        count.text = "已采集 " + routeDraft.manifest.samples.size + " 个点"
                                        status.text = if (recording) "拐角三个视角已保存，已自动继续录制。" else "拐角三个视角已保存，当前仍暂停，可点继续录制。"
                                        speech.speak(status.text.toString())
                                    }
                                }, { status.text = errorText(it); nextView() })
                            }
                        }
                    }, { error -> if (gate.accepts(token)) { frameBusy = false; status.text = errorText(error); nextView() } })
                }.show()
        }
        nextView()
    }
    body.button("采集左转拐角：转前、转中、转后") { corner(Turn.left) }
    body.button("采集右转拐角：转前、转中、转后") { corner(Turn.right) }
    body.button("到达终点，保存录制", NaviStyle.GREEN) {
        if (frameBusy || savePending || cornerActive) { message("正在保存画面，请稍后再点保存录制。"); return@button }
        recording = false
        sample(complete = { showDraftDetail(routeDraft) })
    }
    val more = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; visibility = View.GONE }
    body.button("更多采集选项（一般不用）", NaviStyle.BLUE, outlined = true) { more.visibility = if (more.visibility == View.VISIBLE) View.GONE else View.VISIBLE }
    more.label("自动录制会采集直行画面。只有漏拍明显景物或错过拐角三视角时，才需要手动补拍。", 14f)
    more.button("补拍当前画面") { pendingTurn = Turn.straight; sample(Turn.straight) }
    more.button("漏采左转：补拍转后画面") { pendingTurn = Turn.left; sample(Turn.left) }
    more.button("漏采右转：补拍转后画面") { pendingTurn = Turn.right; sample(Turn.right) }
    more.button("暂存草稿，稍后完成") {
        if (frameBusy || savePending || cornerActive) { message("正在保存画面，请稍后重试。"); return@button }
        recording = false; showDraftDetail(routeDraft)
    }
    body.addView(more)
}

internal fun NativeIndoorActivity.showDrafts() {
    val user = profile ?: return showHome()
    screen("本地路线草稿") { showHome() }
    work("读取本地草稿…", {
        draftRoot.listFiles()?.filter { File(it, "manifest.json").isFile }?.mapNotNull { runCatching { RouteDraft.load(it) }.getOrNull() }
            ?.filter { it.manifest.ownerId == user.id && it.manifest.database == api.connection.database.trimEnd('/') } ?: emptyList()
    }) { drafts ->
        if (drafts.isEmpty()) body.label("当前账号在此项目没有本地录制草稿。")
        drafts.sortedByDescending { it.manifest.createdAt }.forEach { item ->
            body.button(item.manifest.name + " · " + item.manifest.samples.size + "点" + if (File(item.directory, "uploaded").isFile) " · 已上传" else "") { showDraftDetail(item) }
        }
    }
}

internal fun NativeIndoorActivity.showDraftDetail(routeDraft: RouteDraft) {
    val user = profile ?: return showHome()
    var activePage = true
    fun leave(action: () -> Unit) { activePage = false; if (busy) api.cancel(); action() }
    screen("路线草稿") { leave { showDrafts() } }
    resumeLive = { showDraftDetail(RouteDraft.load(routeDraft.directory)) }
    val token = gate.generation
    val alreadyUploaded = File(routeDraft.directory, "uploaded").isFile
    var extracted = routeDraft.featureCount
    body.label(routeDraft.manifest.name, 24f)
    val summary = body.label("", 16f)
    val phase = body.label("", 19f)
    val progressBar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).also { body.addView(it) }
    fun summaryText() { summary.text = "已保存 " + routeDraft.manifest.samples.size + " 个区域，共 " + routeDraft.imageCount + " 张画面；已提取 " + extracted + "/" + routeDraft.imageCount + " 张特征。" }
    fun describe(p: PublishProgress): String = when (p.stage) {
        PublishStage.features -> "第1/4步：提取导航画面 " + p.done + "/" + p.total
        PublishStage.photos -> "第2/4步：上传参考照片 " + p.done + "/" + p.total
        PublishStage.route -> "第3/4步：保存路线信息"
        PublishStage.endpoints -> "第3/4步：保存起终点 " + p.done + "/" + p.total
        PublishStage.verifying -> "第4/4步：从服务器读回并核验路线"
        PublishStage.complete -> "路线已上传并核验，可用于导航"
        PublishStage.paused -> "已暂停，处理进度已保存，可继续上传"
        PublishStage.failed -> "尚未完成：" + p.message
    } + if (p.attempt > 1) "\n连接暂时不稳，正在第" + p.attempt + "/3次尝试" else ""
    fun render(p: PublishProgress) {
        if (p.stage == PublishStage.features) extracted = p.done
        if (p.stage == PublishStage.complete) extracted = routeDraft.imageCount
        summaryText(); phase.text = describe(p)
        progressBar.isIndeterminate = p.total == 0 && p.stage !in listOf(PublishStage.complete, PublishStage.paused, PublishStage.failed)
        if (p.total > 0) { progressBar.max = p.total; progressBar.progress = p.done }
        else if (p.stage == PublishStage.complete) { progressBar.max = 1; progressBar.progress = 1 }
    }
    val checkpoint = RoutePublisher.state(routeDraft)
    val previous = checkpoint.progress
    if (alreadyUploaded) render(PublishProgress(PublishStage.complete)) else {
        summaryText()
        phase.text = if (File(routeDraft.directory, "publication-started").isFile) "上次进度：" + describe(previous) + "\n已上传照片 " + checkpoint.photos.size + "/" + routeDraft.imageCount + " 张。点下方按钮继续处理。" else "画面已保存在手机。生成、上传并核验完成后，路线才会出现在地图中。"
        progressBar.visibility = View.GONE
    }
    body.label("处理分为特征提取、照片上传、路线保存和服务器核验。退出会保留进度，之后可继续。", 14f)
    if (user.admin && !alreadyUploaded) {
        val locked = extracted > 0 || File(routeDraft.directory, "publication-started").isFile
        if (!locked) body.button("继续录制") { if (!busy) showRecording(routeDraft) }
        lateinit var publish: Button
        publish = body.button(if (locked) "继续生成并上传导航路线" else "生成并上传导航路线", NaviStyle.GREEN) {
            require(routeDraft.manifest.samples.size >= 2) { "至少录制两个点后才能生成路线" }
            if (busy) return@button
            publish.isEnabled = false; publish.text = "正在处理…"; progressBar.visibility = View.VISIBLE
            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            val nodeNames = nodes.associate { it.id to it.name }
            work("准备继续处理路线…", {
                val fresh = RouteDraft.load(routeDraft.directory)
                val publisher = RoutePublisher(api, user, IndoorReferenceStore(filesDir, api.connection.database, user.id), nodeNames,
                    active = { if (!activePage || !gate.accepts(token) || Thread.currentThread().isInterrupted) throw CancellationException("已暂停，处理进度已保存") },
                    prepare = { prepareImage(it, 960) })
                publisher.publish(fresh) { state -> runOnUiThread { if (gate.accepts(token)) render(state) } }
            }, failed = {
                window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                publish.isEnabled = true; publish.text = "从上次进度继续上传"
                render(RoutePublisher.state(routeDraft).progress)
            }) { path ->
                window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                paths = paths.filter { it.id != path.id } + path
                diagnostic("route_uploaded", mapOf("path_id" to path.id, "samples" to path.waypoints.size, "verified" to true))
                render(PublishProgress(PublishStage.complete, path.waypoints.size, path.waypoints.size))
                publish.isEnabled = false; publish.text = "已完成：路线可用于导航"
                speech.speak("路线已上传并核验，可以返回地图查看。", force = true)
                AlertDialog.Builder(this).setTitle("路线已可用").setMessage("“" + path.name + "”已在服务器核验完成。")
                    .setPositiveButton("查看地图") { _, _ -> leave { selectedMap?.let { showMap(it.id) } ?: showMaps() } }
                    .setNegativeButton("留在此页", null).show()
            }
        }
    }
    body.button(if (alreadyUploaded) "查看已上传路线" else "返回地图（保留处理进度）", NaviStyle.BLUE, outlined = true) {
        leave { selectedMap?.let { showMap(it.id) } ?: showMaps() }
    }
    val details = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; visibility = View.GONE }
    body.button("查看采集详情", NaviStyle.BLUE, outlined = true) { details.visibility = if (details.visibility == View.VISIBLE) View.GONE else View.VISIBLE }
    routeDraft.manifest.samples.forEachIndexed { i, raw -> details.label("第" + (i + 1) + "个区域 · " + when (raw.turn) { Turn.left -> "左转"; Turn.right -> "右转"; Turn.straight -> "直行" } + " · " + (1 + raw.views.orEmpty().size) + "张画面", 14f) }
    body.addView(details)
}
