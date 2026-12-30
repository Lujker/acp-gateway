package io.github.lujker.acpgw.lan;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.util.AttributeSet;
import android.view.View;

/** Relative sizes only. The three adjacent labels also provide exact accessible counts. */
public final class CountBar extends View {
    private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path clip = new Path();
    private final int success, error, skip;
    private float green, red;

    public CountBar(Context context, AttributeSet attrs) {
        super(context, attrs);
        success = context.getColor(R.color.mint);
        error = context.getColor(R.color.pink);
        skip = context.getColor(R.color.blue);
    }

    void counts(ReportData report) {
        long total = (long) report.passed + report.failed + report.skipped;
        setVisibility(total == 0 ? GONE : VISIBLE);
        if (total == 0) return;
        green = (float) report.passed / total;
        red = (float) ((long) report.passed + report.failed) / total;
        invalidate();
    }

    @Override
    protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
        clip.reset();
        clip.addRoundRect(0, 0, width, height, height / 2f, height / 2f, Path.Direction.CW);
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        float width = getWidth(), height = getHeight();
        int mark = canvas.save();
        canvas.clipPath(clip);
        fill.setColor(success);
        canvas.drawRect(0, 0, width * green, height, fill);
        fill.setColor(error);
        canvas.drawRect(width * green, 0, width * red, height, fill);
        fill.setColor(skip);
        canvas.drawRect(width * red, 0, width, height, fill);
        canvas.restoreToCount(mark);
    }
}
