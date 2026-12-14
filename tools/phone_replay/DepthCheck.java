package com.elabrador.mobilenavigation;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import java.io.*;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import org.json.JSONArray;
import org.json.JSONObject;

/** Run the installed rear-camera Metric3D path on geometrically matched D455f RGB. */
public final class DepthCheck {
    public static void main(String[] args) throws Exception {
        File root=new File(args[0]);
        JSONArray rows=new JSONArray(new String(Files.readAllBytes(new File(root,"index.json").toPath()),"UTF-8"));
        int[] pixels=new int[448*336];
        try(MonocularDepth net=new MonocularDepth(new File(args[1]),new File(args[2]),new File(args[3]))) {
            for(int i=0;i<rows.length();i++) {
                JSONObject info=rows.getJSONObject(i);
                Bitmap frame=BitmapFactory.decodeFile(new File(root,i+".png").getPath());
                if(frame.getWidth()!=448||frame.getHeight()!=336) throw new IllegalArgumentException("Size");
                frame.getPixels(pixels,0,448,0,0,448,336);
                frame.recycle();
                MonocularDepth.Result estimate=net.estimatePhone(pixels,(float)info.getDouble("fx"),true,0,448);
                ByteBuffer buf=ByteBuffer.allocate(pixels.length*4).order(ByteOrder.LITTLE_ENDIAN);
                buf.asFloatBuffer().put(estimate.getMetricDepth());
                Files.write(new File(root,i+".pred").toPath(),buf.array());
                estimate.getPreview().recycle();
            }
        }
        System.out.println(rows.length());
    }
}
