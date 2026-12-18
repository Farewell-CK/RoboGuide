package com.seaway.guideassistant.naviindoor.data
import org.junit.Assert.*
import org.junit.Test
import org.junit.Rule
import org.junit.rules.TemporaryFolder
import java.io.File
class IndoorReferenceStoreTest {
    @get:Rule val temp=TemporaryFolder()
    @Test fun privatePhotosAreSeparatedByDatabaseAndUser(){
        val a=IndoorReferenceStore(temp.root,"https://one.invalid","a");a.save("id",byteArrayOf(1))
        assertNull(IndoorReferenceStore(temp.root,"https://one.invalid","b").read("id"))
        assertNull(IndoorReferenceStore(temp.root,"https://two.invalid","a").read("id"))
        assertArrayEquals(byteArrayOf(1),IndoorReferenceStore(temp.root,"https://one.invalid/","a").read("id"))
    }
    @Test fun oldDraftFramesAndExistingMasksCanBeUsedWithoutRedownloading(){
        val drafts=temp.newFolder("drafts");val d=RouteDraft.create(drafts,"r","a","b",Profile("u","e","admin",null),"https://one.invalid")
        d.append(byteArrayOf(1,2),0.0);val id=d.manifest.samples.single().id
        File(d.directory,"mask-"+id+".png").writeBytes(byteArrayOf(3,4))
        val store=IndoorReferenceStore(temp.root,"https://one.invalid","u")
        store.importDrafts(drafts,"https://one.invalid","u",setOf(id))
        assertArrayEquals(byteArrayOf(1,2),store.read(id));assertArrayEquals(byteArrayOf(3,4),store.read(id,true))
    }
    @Test fun importingDraftsDoesNotMixAnotherAccountsPictures(){
        val drafts=temp.newFolder("drafts");val d=RouteDraft.create(drafts,"r","a","b",Profile("other","e","admin",null),"https://one.invalid")
        d.append(byteArrayOf(1),0.0);val id=d.manifest.samples.single().id
        val store=IndoorReferenceStore(temp.root,"https://one.invalid","u")
        store.importDrafts(drafts,"https://one.invalid","u",setOf(id));assertNull(store.read(id))
    }
    @Test fun cornerSideViewsAlsoSurviveDraftImport(){
        val drafts=temp.newFolder("drafts");val d=RouteDraft.create(drafts,"r","a","b",Profile("u","e","admin",null),"https://one.invalid")
        File(d.directory,"before.jpg").writeBytes(byteArrayOf(8));d.append(byteArrayOf(9),90.0,views=listOf(RawView("before","before.jpg",0.0)))
        val store=IndoorReferenceStore(temp.root,"https://one.invalid","u")
        store.importDrafts(drafts,"https://one.invalid","u",setOf("before"));assertArrayEquals(byteArrayOf(8),store.read("before"))
    }
}
