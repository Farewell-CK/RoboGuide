package com.elabrador.mobilenavigation;

import com.elabrador.mobilenavigation.archive.NavigationArchive;
import org.json.JSONObject;
import java.io.*;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.Objects;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.Semaphore;
import android.os.SystemClock;

/** Capture on the map worker and package the owned files on a serial archive worker. */
final class FullMapRecorder {
    private static final Semaphore snapshotSlots = new Semaphore(3);
    private static final ExecutorService archiveWorker = Executors.newSingleThreadExecutor(action -> {
        Thread thread = new Thread(action, "full-map-archive");
        thread.setDaemon(true);
        return thread;
    });
    private static File previous;
    private static NavigationRecording.CameraSegment segment;
    private static long generation = -1, sequence;
    private static JSONObject lastMetadata;
    private static boolean forceCheckpoint;
    static synchronized void record(long handle,FrameEvidence evidence) {
        if (!NavigationRecording.active(evidence.recordingSegment)) return;
        boolean phone = NavigationRecording.PHONE.equals(evidence.recordingSegment.source);
        File occupancy = null;
        File semantics = null;
        boolean slot = false;
        try {
            snapshotSlots.acquire();
            slot = true;
            occupancy = NavigationArchive.stagingFileFor(evidence.recordingSessionId, "ot");
            semantics = new File(occupancy.getPath() + ".sem");
            long started = SystemClock.elapsedRealtimeNanos();
            int leaves = NativeMapArchive.nativeSaveVerified(handle, occupancy.getAbsolutePath());
            if (phone) timing(evidence, "phone_perf_snapshot_ready", started);

            File frozenOccupancy = occupancy;
            File frozenSemantics = semantics;
            Future<?> pending = archiveWorker.submit(() -> {
                try {
                    packageSnapshot(frozenOccupancy, frozenSemantics, leaves, evidence, phone);
                } finally {
                    discard(frozenOccupancy);
                    discard(frozenSemantics);
                    snapshotSlots.release();
                }
            });
            slot = false;
            occupancy = null;
            semantics = null;
            if (!phone) await(pending);
        } catch (Exception | LinkageError error) {
            if (error instanceof InterruptedException) Thread.currentThread().interrupt();
            problem(evidence, error);
        } finally {
            discard(occupancy);
            discard(semantics);
            if (slot) snapshotSlots.release();
        }
    }

    private static void packageSnapshot(File occupancy, File semantics, int leaves,
                                        FrameEvidence evidence, boolean phone) {
        String id = evidence.recordingSessionId;
        if (evidence.recordingSegment != segment || generation != evidence.generation) {
            if (segment != null && Objects.equals(id, segment.sessionId)) seal();
            discard(previous);
            previous = null;
            segment = evidence.recordingSegment;
            generation = evidence.generation;
            sequence = 0;
            lastMetadata = null;
            forceCheckpoint = true;
        }
        File next=null,artifact=null;
        try {
            long started = SystemClock.elapsedRealtimeNanos();
            next=NavigationArchive.stagingFileFor(id,"navmap");
            MapBundle.write(occupancy,semantics,next);
            long nextSequence=sequence+1;
            JSONObject meta=NavigationRecording.evidence(evidence);NavigationRecording.put(meta,"sequence",nextSequence);
            NavigationRecording.put(meta,"scope","complete_current_native_tree");NavigationRecording.put(meta,"historical_crop_radius_m",10);
            NavigationRecording.put(meta,"format","zip:occupancy.ot+semantics.bin; NSEM0001; topology/occupancy and full semantic fields verified");
            NavigationRecording.put(meta,"leaf_count",leaves);NavigationRecording.put(meta,"sha256",hash(next));
            // Verification confirms this private snapshot, not admission or persistence of its chain.
            NavigationArchive.eventFor(id,"octomap_full_snapshot_verified",meta);
            String type,extension;
            if(previous==null||forceCheckpoint||nextSequence%10==0) {
                type="octomap_full_checkpoint";extension="navmap";
                NavigationRecording.put(meta,"checkpoint_reason",previous==null?"first_snapshot":forceCheckpoint?"generation_or_chain_gap":"periodic");
                artifact=NavigationArchive.stagingFileFor(id,extension);Files.copy(next.toPath(),artifact.toPath());
            } else {
                type="octomap_full_delta";extension="gz";
                artifact=NavigationArchive.stagingFileFor(id,extension);SnapshotPatch.create(previous,next,artifact);
                NavigationRecording.put(meta,"base_sha256",hash(previous));NavigationRecording.put(meta,"delta_format","gzip:DataOutput big-endian magic NDT1,target_length_i64,(offset_i64,length_i32,bytes)*,offset=-1");
            }
            if(!NavigationArchive.fileFor(id,type,extension,artifact,meta)){
                forceCheckpoint=true;
                NavigationArchive.problemFor(id,"octomap_full_chain_gap",segment.tag(NavigationRecording.j(
                        "reason","artifact_not_admitted","attempted_sequence",nextSequence,"artifact_type",type,
                        "generation",evidence.generation,"inference_id",evidence.inferenceId,"next_requires_checkpoint",true)));
                return;
            }
            // fileFor owns artifact after admission. Keep the old baseline until that succeeds.
            artifact=null;
            discard(previous);previous=next;next=null;lastMetadata=meta;sequence=nextSequence;forceCheckpoint=false;
            NavigationArchive.eventFor(id,"octomap_full_chain_admitted",segment.tag(NavigationRecording.j(
                    "sequence",sequence,"generation",evidence.generation,"inference_id",evidence.inferenceId,
                    "artifact_type",type,"sha256",meta.optString("sha256"),
                    "persistence_confirmation","artifact_event_and_manifest")));
            if (phone) timing(evidence, "phone_perf_snapshot_packaged", started);
        }catch(Exception|LinkageError error) {
            forceCheckpoint=true;
            problem(evidence, error);
        }finally{
            // Only private or rejected files remain here; admitted files may be moving on the writer.
            discard(artifact);discard(next);
        }
    }
    static synchronized void finish() {
        try {
            await(archiveWorker.submit(FullMapRecorder::seal));
        } catch (ExecutionException error) {
            NavigationArchive.problemFor(NavigationArchive.activeSessionId(), "octomap_final_snapshot_failed",
                    NavigationRecording.j("error", error.toString()));
        }
    }

    private static void await(Future<?> completion) throws ExecutionException {
        boolean interrupted = false;
        try {
            for (;;) {
                try {
                    completion.get();
                    return;
                } catch (InterruptedException error) {
                    interrupted = true;
                }
            }
        } finally {
            if (interrupted) Thread.currentThread().interrupt();
        }
    }

    private static void problem(FrameEvidence evidence, Throwable error) {
        JSONObject metadata = NavigationRecording.evidence(evidence);
        NavigationRecording.put(metadata, "error", error.toString());
        NavigationArchive.problemFor(evidence.recordingSessionId, "octomap_full_export_failed", metadata);
    }

    private static void timing(FrameEvidence evidence, String type, long started) {
        JSONObject metadata = NavigationRecording.evidence(evidence);
        NavigationRecording.put(metadata, "duration_ns", SystemClock.elapsedRealtimeNanos() - started);
        NavigationArchive.eventFor(evidence.recordingSessionId, type, metadata);
    }

    private static void seal() {
        if(previous!=null&&segment!=null) {
            if(!NavigationArchive.fileFor(segment.sessionId,"octomap_full_final_snapshot","navmap",previous,lastMetadata)){
                forceCheckpoint=true;
                NavigationArchive.problemFor(segment.sessionId,"octomap_final_snapshot_failed",
                        segment.tag(NavigationRecording.j("reason","artifact_not_admitted")));
            }else previous=null;
        }
    }
    private static void discard(File file){
        if(file==null)return;
        try{Files.deleteIfExists(file.toPath());}
        catch(Exception error){NavigationArchive.problemFor(segment==null?null:segment.sessionId,"octomap_staging_cleanup_failed",NavigationRecording.j("file",file.getName(),"error",error.toString()));}
    }
    private static String hash(File file)throws Exception {
        MessageDigest d=MessageDigest.getInstance("SHA-256");try(InputStream in=new FileInputStream(file)){byte[] b=new byte[65536];int n;while((n=in.read(b))!=-1)d.update(b,0,n);}
        StringBuilder out=new StringBuilder();for(byte b:d.digest())out.append(String.format(java.util.Locale.US,"%02x",b&255));return out.toString();
    }
}
