package com.seaway.guideassistant.naviindoor.data
import com.seaway.guideassistant.naviindoor.core.*
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.time.Instant
import java.util.concurrent.CancellationException

enum class PublishStage { features, photos, route, endpoints, verifying, complete, paused, failed }
data class PublishProgress(val stage: PublishStage = PublishStage.features, val done: Int = 0, val total: Int = 0, val attempt: Int = 1, val message: String = "")
data class PublishCheckpoint(val photos: MutableMap<String, String> = linkedMapOf(), var progress: PublishProgress = PublishProgress())

/** A resumable publication finishes only after the authenticated server returns a usable route. */
class RoutePublisher(private val api: NaviApi, private val user: Profile, private val photos: IndoorReferenceStore,
                     private val names: Map<String, String>, private val active: () -> Unit = {},
                     private val prepare: (ByteArray) -> ByteArray = { it }, private val retries: TransferRetry = TransferRetry()) {
    companion object {
        fun state(draft: RouteDraft): PublishCheckpoint = File(draft.directory, "publication.json").takeIf { it.isFile }?.let {
            runCatching { NaviJson.gson.fromJson(it.readText(), PublishCheckpoint::class.java) }.getOrNull()
        } ?: PublishCheckpoint()
    }
    fun publish(draft: RouteDraft, progress: (PublishProgress) -> Unit): IndoorPath {
        require(draft.manifest.ownerId == user.id && draft.manifest.database == api.connection.database.trimEnd('/')) { "草稿属于其他账号或项目" }
        val checkpoint = state(draft)
        fun save() {
            val target = File(draft.directory, "publication.json"); val temporary = File(draft.directory, "publication.tmp")
            temporary.writeText(NaviJson.gson.toJson(checkpoint))
            Files.move(temporary.toPath(), target.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
        }
        fun update(stage: PublishStage, done: Int = 0, total: Int = 0, attempt: Int = 1, message: String = "") {
            checkpoint.progress = PublishProgress(stage, done, total, attempt, message); save(); progress(checkpoint.progress)
        }
        fun <T> transfer(action: () -> T): T = retries.run(active, { attempt ->
            val p = checkpoint.progress; update(p.stage, p.done, p.total, attempt)
        }, action)
        try {
            active()
            File(draft.directory, "publication-started").writeText(Instant.now().toString())
            update(PublishStage.features, draft.featureCount, draft.imageCount)
            val path = draft.process(api, user, active = active, retrying = { attempt ->
                update(PublishStage.features, draft.featureCount, draft.imageCount, attempt)
            }, prepare = prepare) { done, total -> update(PublishStage.features, done, total) }
            val images = draft.manifest.samples.flatMap { raw -> listOf(RawView(raw.id, raw.filename, raw.heading)) + raw.views.orEmpty() }
            update(PublishStage.photos, 0, images.size)
            images.forEachIndexed { index, view ->
                active()
                val bytes = prepare(File(draft.directory, view.filename).readBytes())
                photos.save(view.id, bytes)
                File(draft.directory, "mask-" + view.id + ".png").takeIf { it.isFile }?.let { photos.save(view.id, it.readBytes(), true) }
                val hash = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
                if (checkpoint.photos[view.id] != hash) {
                    transfer { api.uploadReference(view.id, bytes) }
                    checkpoint.photos[view.id] = hash; save()
                }
                update(PublishStage.photos, index + 1, images.size)
            }
            active(); update(PublishStage.route)
            transfer { api.savePath(path, user) }
            val endpoints = listOf(draft.manifest.samples.first() to path.startId, draft.manifest.samples.last() to path.endId)
            endpoints.forEachIndexed { index, (raw, nodeId) ->
                active(); update(PublishStage.endpoints, index, 2)
                transfer { api.write("place_embeddings", obj("id" to raw.id, "node_id" to nodeId,
                    "place_name" to (names[nodeId] ?: draft.manifest.name), "embedding" to NaviJson.gson.toJson(raw.embedding),
                    "user_id" to user.id, "organization_id" to user.organizationId, "created_at" to raw.timestamp), upsert = true) }
                update(PublishStage.endpoints, index + 1, 2)
            }
            active(); update(PublishStage.verifying)
            val saved = transfer { api.savedPath(path.id, user) }
            require(saved.id == path.id && saved.startId == path.startId && saved.endId == path.endId &&
                saved.waypoints.map { it.id } == path.waypoints.map { it.id } &&
                saved.waypoints.zip(path.waypoints).all { (actual, expected) ->
                    cosine(actual.embedding, expected.embedding) > .9999 && actual.turn == expected.turn &&
                        kotlin.math.abs(relativeHeading(actual.heading, expected.heading)) < 1.0 &&
                        actual.views.orEmpty().map { it.id } == expected.views.orEmpty().map { it.id } &&
                        actual.views.orEmpty().zip(expected.views.orEmpty()).all { (a, e) ->
                            cosine(a.embedding, e.embedding) > .9999 && kotlin.math.abs(relativeHeading(a.heading, e.heading)) < 1.0
                        }
                }) { "服务器返回的路线不完整，请保留草稿并继续上传" }
            File(draft.directory, "uploaded").writeText(Instant.now().toString())
            update(PublishStage.complete, saved.waypoints.size, saved.waypoints.size)
            return saved
        } catch (error: Exception) {
            val p = checkpoint.progress
            val cancelled = error is CancellationException || error is InterruptedException
            update(if (cancelled) PublishStage.paused else PublishStage.failed, p.done, p.total,
                message = if (cancelled) "已暂停，进度已保存" else when (p.stage) {
                    PublishStage.features -> "提取画面"
                    PublishStage.photos -> "上传照片"
                    PublishStage.route -> "保存路线"
                    PublishStage.endpoints -> "保存起终点"
                    PublishStage.verifying -> "核验服务器路线"
                    else -> "处理路线"
                } + "未完成：" + error.message.orEmpty().take(180))
            throw error
        }
    }
}
