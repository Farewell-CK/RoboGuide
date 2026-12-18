package com.seaway.guideassistant.naviindoor.core

import org.junit.Assert.*
import org.junit.Test

class OutdoorShopMatchTest {
    private fun vector(index: Int) = List(768) { if (it == index) 1.0 else 0.0 }
    private val refs = List(3) { vector(0) }

    @Test fun requiresReferenceDataAndDistinctPositiveCaptures() {
        assertFalse(OutdoorShopMatcher(refs.take(2)).observe(vector(0), 100).matched)
        val matcher = OutdoorShopMatcher(refs)
        assertFalse(matcher.observe(vector(0), 100).matched)
        assertFalse(matcher.observe(vector(0), 100).matched)
        assertTrue(matcher.observe(vector(0), 200).matched)
    }

    @Test fun mismatchAndLongGapsResetConfirmation() {
        val matcher = OutdoorShopMatcher(refs)
        matcher.observe(vector(0), 100)
        assertFalse(matcher.observe(vector(1), 200).matched)
        assertFalse(matcher.observe(vector(0), 300).matched)
        assertFalse(matcher.observe(vector(0), 21_000).matched)
        assertTrue(matcher.observe(vector(0), 21_100).matched)
    }

    @Test fun accountsAndShopBranchesUseSeparateReferences() {
        val a = OutdoorShopTarget("便利店", "北门", 39.0, 116.0)
        val b = a.copy(address = "南门")
        assertNotEquals(a.storageKey("u", "https://example.com"), b.storageKey("u", "https://example.com"))
        assertNotEquals(a.storageKey("u", "https://example.com"), a.storageKey("v", "https://example.com"))
    }
}
