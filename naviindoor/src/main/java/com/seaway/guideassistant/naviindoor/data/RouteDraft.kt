package com.seaway.guideassistant.naviindoor.data

import com.seaway.guideassistant.naviindoor.core.*
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.time.Instant
import java.util.UUID

data class RawView(val id: String, val filename: String, val heading: Double, val embedding: List<Double>? = null)

data class RawSample(val id: String, val filename: String, val heading: Double, val turn: Turn,
                     val timestamp: String, val embedding: List<Double>? = null, val recordedSteps: Int? = null, val recordedVio: VioPosition? = null, val views: List<RawView>? = null)
data class DraftManifest(val id: String, val name: String, val startId: String, val endId: String,
                         val ownerId: String, val database: String, val createdAt: String,
                         val samples: MutableList<RawSample> = mutableListOf(), val featureProfile: String? = null)
/** Raw camera frames survive loss of connectivity and interrupted feature uploads. */
class RouteDraft(val directory: File, val manifest: DraftManifest) {
    @Synchronized fun save() {
        directory.mkdirs()
        val temp = File(directory, "manifest.tmp")
        temp.writeText(NaviJson.gson.toJson(manifest), Charsets.UTF_8)
        Files.move(temp.toPath(), File(directory, "manifest.json").toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
    }
    @Synchronized fun append(bytes: ByteArray, heading: Double, explicitTurn: Turn? = null, recordedSteps: Int? = null, recordedVio: VioPosition? = null, views: List<RawView>? = null) {
        require(heading.isFinite() && bytes.isNotEmpty())
        val change = manifest.samples.lastOrNull()?.let { relativeHeading(it.heading, heading) } ?: 0.0
        val turn = explicitTurn ?: if (kotlin.math.abs(change) < 45) Turn.straight else if (change > 0) Turn.right else Turn.left
        val id = UUID.randomUUID().toString()
        val filename = id + ".jpg"
        File(directory, filename).writeBytes(bytes)
        manifest.samples.add(RawSample(id, filename, normalizeHeading(heading), turn, Instant.now().toString(), recordedSteps = recordedSteps, recordedVio = recordedVio, views = views))
        save()
    }
    val imageCount get() = manifest.samples.sumOf { 1 + it.views.orEmpty().size }
    val featureCount get() = manifest.samples.sumOf { (if (it.embedding != null) 1 else 0) + it.views.orEmpty().count { view -> view.embedding != null } }
    fun process(api: NaviApi, profile: Profile, active: () -> Unit = {}, retrying: (Int) -> Unit = {},
                prepare: (ByteArray) -> ByteArray = { it }, progress: (Int, Int) -> Unit): IndoorPath {
        require(manifest.ownerId == profile.id && manifest.database == api.connection.database.trimEnd('/')) { "草稿属于其他账号或项目，请切换回录制时的连接" }
        val encodingProfile = manifest.featureProfile ?: "raw-v1"
        val retries = TransferRetry()
        var done = featureCount; val total = imageCount
        progress(done, total)
        fun encodeReference(id: String, filename: String): List<Double> {
            active()
            val bytes = prepare(File(directory, filename).readBytes())
            if (manifest.featureProfile == null) return retries.run(active, retrying) { api.encode(bytes, recording = true) }
            val scene = retries.run(active, retrying) { api.encodeScene(bytes, encodingProfile, preview = encodingProfile == "person-fill-v1", recording = true) }
            File(directory, "static-" + id + ".jpg").writeBytes(scene.image ?: bytes)
            return scene.embedding
        }
        for (i in manifest.samples.indices) {
            active()
            var raw = manifest.samples[i]
            if (raw.embedding == null) {
                val embedding = encodeReference(raw.id, raw.filename)
                synchronized(this) { raw = raw.copy(embedding = embedding); manifest.samples[i] = raw; save() }
                done++; progress(done, total)
            }
            for (j in raw.views.orEmpty().indices) {
                val view = raw.views!![j]
                if (view.embedding == null) {
                    val embedding = encodeReference(view.id, view.filename)
                    synchronized(this) {
                        val views = raw.views!!.toMutableList(); views[j] = view.copy(embedding = embedding)
                        raw = raw.copy(views = views); manifest.samples[i] = raw; save()
                    }
                    done++; progress(done, total)
                }
            }
        }
        val waypoints = manifest.samples.mapIndexed { i, raw ->
            Waypoint(raw.id, i, raw.embedding!!, raw.heading, raw.turn, timestamp = raw.timestamp,
                headingChange = if (i == 0) 0.0 else relativeHeading(manifest.samples[i - 1].heading, raw.heading),
                recordedSteps = raw.recordedSteps,
                views = raw.views?.map { WaypointView(it.id, it.embedding!!, it.heading) },
                distanceFromPrevious = recordingDistance(manifest.samples.getOrNull(i - 1)?.recordedVio, raw.recordedVio))
        }
        val path = IndoorPath(manifest.id, manifest.name, manifest.startId, manifest.endId, waypoints, manifest.createdAt).also { it.validate() }
        return if (encodingProfile == "static-local-v2") referenceAreas(path) else path
    }
    companion object {
        fun create(base: File, name: String, startId: String, endId: String, profile: Profile, database: String, featureProfile: String? = null): RouteDraft {
            val id = UUID.randomUUID().toString()
            return RouteDraft(File(base, id), DraftManifest(id, name, startId, endId, profile.id, database.trimEnd('/'), Instant.now().toString(), featureProfile = featureProfile)).also { it.save() }
        }
        fun load(directory: File): RouteDraft = RouteDraft(directory,
            NaviJson.gson.fromJson(File(directory, "manifest.json").readText(Charsets.UTF_8), DraftManifest::class.java))
    }
}
