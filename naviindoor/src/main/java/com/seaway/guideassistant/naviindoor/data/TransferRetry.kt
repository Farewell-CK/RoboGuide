package com.seaway.guideassistant.naviindoor.data
import java.io.IOException
/** Only repeat idempotent feature extraction and upserts, never registration or email actions. */
class TransferRetry(private val wait: (Long) -> Unit = { Thread.sleep(it) }) {
    fun <T> run(active: () -> Unit = {}, retrying: (Int) -> Unit = {}, action: () -> T): T {
        var attempt = 0
        while (true) {
            active()
            try { return action() }
            catch (error: Exception) {
                active()
                if (attempt >= 2 || !(error is IOException || error is ApiFailure && error.status in setOf(408,429,500,502,503,504,520,522,524,525,526))) throw error
                attempt++; retrying(attempt + 1); wait(if (attempt == 1) 500 else 1500)
            }
        }
    }
}
