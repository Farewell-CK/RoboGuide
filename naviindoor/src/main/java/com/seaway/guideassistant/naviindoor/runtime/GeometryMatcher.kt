package com.seaway.guideassistant.naviindoor.runtime
import com.seaway.guideassistant.naviindoor.core.GeometryEvidence
interface GeometryMatcher: AutoCloseable {
    fun isPrepared(id: String): Boolean
    fun prepare(references: List<LocalGeometryVerifier.Reference>)
    fun verify(image: ByteArray, mask: ByteArray?, references: List<LocalGeometryVerifier.Reference>): Map<String, GeometryEvidence>
}
