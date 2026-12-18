package com.seaway.guideassistant.naviindoor.data
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
/** Photos stay scoped to the database and signed-in user. Downloads never change route embeddings. */
class IndoorReferenceStore(base: File, database: String, userId: String) {
    private fun hash(text: String) = MessageDigest.getInstance("SHA-256").digest(text.toByteArray()).joinToString("") { "%02x".format(it) }
    val namespace = hash(database.trimEnd('/') + "\n" + userId)
    private val directory = File(base, "indoor-reference-v49/" + namespace)
    private fun file(id: String, mask: Boolean) = File(directory, hash(id) + if (mask) "-mask.png" else ".jpg")
    fun read(id: String, mask: Boolean = false): ByteArray? = file(id, mask).takeIf { it.isFile }?.readBytes()
    @Synchronized fun save(id: String, bytes: ByteArray, mask: Boolean = false) {
        require(bytes.isNotEmpty() && bytes.size <= if (mask) 1024 * 1024 else 24 * 1024 * 1024)
        directory.mkdirs(); val destination = file(id, mask); val temporary = File(directory, destination.name + ".tmp")
        temporary.writeBytes(bytes)
        Files.move(temporary.toPath(), destination.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
    }
    fun importDrafts(draftRoot: File, database: String, userId: String, wanted: Set<String>) {
        draftRoot.listFiles()?.filter { File(it, "manifest.json").isFile }?.forEach { folder ->
            val draft = runCatching { RouteDraft.load(folder) }.getOrNull() ?: return@forEach
            if (draft.manifest.ownerId != userId || draft.manifest.database != database.trimEnd('/')) return@forEach
            val views = draft.manifest.samples.flatMap { raw -> listOf(RawView(raw.id, raw.filename, raw.heading)) + raw.views.orEmpty() }
            views.filter { it.id in wanted }.forEach { view ->
                if (read(view.id) == null) File(folder, view.filename).takeIf { it.isFile }?.let { save(view.id, it.readBytes()) }
                if (read(view.id, true) == null) File(folder, "mask-" + view.id + ".png").takeIf { it.isFile }?.let { save(view.id, it.readBytes(), true) }
            }
        }
    }
}
