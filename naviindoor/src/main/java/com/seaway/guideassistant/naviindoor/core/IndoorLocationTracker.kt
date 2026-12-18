package com.seaway.guideassistant.naviindoor.core
/** Initial localization needs consecutive high-similarity frames and separate place candidates. */
class IndoorLocationTracker(private val continuityMs: Long = 6000) {
    private var pending: String? = null
    private var count = 0
    private var lastAt = -1L
    val confirmations get() = count
    var best: LocationCandidate? = null; private set
    var ambiguous = false; private set
    fun reset() { pending = null; count = 0; lastAt = -1; best = null; ambiguous = false }
    @Suppress("UNUSED_PARAMETER")
    fun observe(vector: List<Double>, references: List<LocationReference>, local: Map<String, GeometryEvidence>, at: Long): List<LocationCandidate> {
        if (at <= lastAt || lastAt >= 0 && at-lastAt < 350) return emptyList()
        if (lastAt >= 0 && at-lastAt > continuityMs) reset()
        lastAt = at
        best = null; ambiguous = false
        val ranked = rankLocations(vector, references)
        val winner = ranked.firstOrNull()
        if (winner == null || winner.score < .78) { pending=null;count=0;return emptyList() }
        if (ranked.getOrNull(1)?.let { winner.score-it.score < .05 } == true) { pending=null;count=0;ambiguous=true;return emptyList() }
        best = winner
        count = if (pending == winner.reference.nodeId) count+1 else 1; pending=winner.reference.nodeId
        return if (count >= 3) ranked.take(3) else emptyList()
    }
}
