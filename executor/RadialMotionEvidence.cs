using System;
using System.Collections.Generic;
using System.Linq;

internal static class RadialMotionEvidence {
    internal static bool Matches(IList<double[]> rows, int rods, double requested, double pinion, double cam) {
        return rows.Count==81 && rods>=2 &&
            rows.All(row=>row!=null && row.Length==rods &&
                row.All(v=>!Double.IsNaN(v) && !Double.IsInfinity(v)) && row.Max()-row.Min()<.15) &&
            Math.Abs(pinion-Math.Abs(requested))<.5 && cam>.1 && !Double.IsInfinity(cam) &&
            rows[40].All(v=>Math.Abs(v)>.1) && rows[80].All(v=>Math.Abs(v)<.1);
    }
}
