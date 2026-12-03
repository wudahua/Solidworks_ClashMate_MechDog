using System;
using System.Linq;
using System.Text;

class RadialMotionEvidenceTests {
    static void Check(bool condition) {
        if(!condition) throw new Exception("Radial motion evidence assertion failed");
    }
    static void Main() {
        Console.OutputEncoding=new UTF8Encoding(false);
        var rows=Enumerable.Range(0,81).Select(i=>Enumerable.Repeat(-4*Math.Sin(Math.PI*i/80),5).ToArray()).ToArray();
        Func<bool> valid=()=>RadialMotionEvidence.Matches(rows,5,60,60,14.84);
        Check(valid());
        Check(!RadialMotionEvidence.Matches(rows,4,60,60,14.84));
        Check(!RadialMotionEvidence.Matches(rows,5,60,59,14.84));
        Check(!RadialMotionEvidence.Matches(rows,5,60,60,0));
        var mid=rows[40];
        rows[40]=new double[5]; Check(!valid()); rows[40]=mid;
        rows[20][1]+=.16; Check(!valid()); rows[20][1]=rows[20][0];
        rows[80]=Enumerable.Repeat(.11,5).ToArray(); Check(!valid());
        rows[80]=new double[5]; rows[60][2]=Double.NaN; Check(!valid());
    }
}
