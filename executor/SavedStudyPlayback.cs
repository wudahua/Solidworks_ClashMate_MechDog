using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Linq;
using System.Windows.Forms;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swmotionstudy;

public partial class Cad {
    // Invoked only by the isolated session-control helper, with a private input directory.
    public object RenderSavedStudy() {
        var input = Path.Combine(Root, "playback-input");
        var paths = Directory.GetFiles(input);
        var marker = Path.Combine(Root,"requested-assembly.txt");
        var assembly = PlaybackParts.SelectRoot(paths,File.Exists(marker)?File.ReadAllText(marker):null);
        var expectedParts = new HashSet<string>(paths.Where(p => p != assembly), StringComparer.OrdinalIgnoreCase);
        if ((Sw.GetDocuments() as object[] ?? new object[0]).Length != 0)
            throw new Exception("PLAYBACK_INSTANCE_NOT_EMPTY");
        Sw.SetCurrentWorkingDirectory(input);
        LoadUserMotion();
        Sw.Visible=true;
        int errors = 0, warnings = 0;
        var configs = (Sw.GetConfigurationNames(assembly) as Array ?? new string[0]).Cast<string>().ToArray();
        var doc = (IModelDoc2)Sw.OpenDoc6(assembly, 2, 3, configs.Length==1 ? configs[0] : "", ref errors, ref warnings);
        if (doc == null || errors != 0) throw new Exception("PLAYBACK_OPEN_FAILED native_error=" + errors);
        var parts = UserComponents(doc);
        if (parts.Length == 0 || parts.Any(c => c.GetModelDoc2() == null))
            throw new Exception("PLAYBACK_REFERENCE_SET_MISMATCH");
        var loaded=(Sw.GetDocuments() as object[] ?? new object[0]).Cast<IModelDoc2>().Select(d=>d.GetPathName()).ToArray();
        if(loaded.Length!=Sw.GetDocumentCount())throw new Exception("PLAYBACK_REFERENCE_SET_MISMATCH inventory_changed");
        var dependencies=PlaybackParts.Check(assembly,expectedParts,parts.Select(c=>c.GetPathName()),loaded,p=>DiskDependencies(p,false));
        var mgr = (IMotionStudyManager)doc.Extension.GetMotionStudyManager();
        var candidates = Names(mgr).Where(n => ((IMotionStudy)mgr.GetMotionStudy(n)).StudyType == 4).ToArray();
        var name = File.ReadAllText(Path.Combine(Root,"requested-study.txt"));
        if (name == "" && candidates.Length == 1) name = candidates[0];
        if (!candidates.Contains(name)) throw new Exception("PLAYBACK_SELECT_SAVED_STUDY " + Json.Serialize(candidates));
        var study = (IMotionStudy)mgr.GetMotionStudy(name);
        int fps = ((IMotionStudyProperties)study.GetProperties(4)).GetFrameRate();
        if (!study.Activate()) throw new Exception("PLAYBACK_STUDY_ACTIVATION_FAILED");
        var duration = study.GetDuration();
        if (!(duration > 0 && duration <= 30)) throw new Exception("PLAYBACK_DURATION_OUT_OF_RANGE");
        int last = (int)Math.Round(duration * fps);
        if (fps < 1 || fps > 1000 || last < 1 || Math.Abs(last/(double)fps-duration)>1e-7)
            throw new Exception("PLAYBACK_SAVED_GRID_UNAVAILABLE");
        bool recalculated=File.Exists(Path.Combine(Root,"recalculate-study"));
        if (recalculated && (!study.Calculate() || Math.Abs(study.GetDuration()-duration)>1e-7 ||
                ((IMotionStudyProperties)study.GetProperties(4)).GetFrameRate()!=fps))
            throw new Exception("PLAYBACK_RECALCULATION_FAILED");
        var results = (IMotionStudyResults)study.GetResults(4);
        if (results == null || results.IsOutOfDate()) throw new Exception("PLAYBACK_SAVED_CACHE_UNAVAILABLE");
        int intervals = Math.Min(last,(int)Math.Ceiling(duration * 10 - 1e-9));
        var output = Directory.CreateDirectory(Path.Combine(Root,"frames")).FullName;
        // Bind every displayed frame to the cached component transforms before issuing any image exports.
        var reference = new List<Dictionary<string,double[]>>();
        for (int i = 0; i <= intervals; ++i) {
            double t = i == intervals ? duration : Math.Round((double)last * i / intervals) / fps;
            SelectPlaybackTime(study,t,duration,i,"read_cache");
            reference.Add(Transforms(doc));
        }
        for (int i = 0; i <= intervals; ++i) {
            double time = i == intervals ? duration : Math.Round((double)last * i / intervals) / fps;
            SelectPlaybackTime(study,time,duration,i,"export");
            // A saved pan/zoom may put most of the assembly outside the export.
            // Fit only once, in the disposable playback document. Do not track
            // the moving bounds on later frames or modify the saved study.
            if(i==0) {
                doc.ViewZoomtofit2();
                // A fit in the interactive viewport can clip moving ends in
                // the bitmap viewport. Keep a fixed margin throughout playback.
                var view=(IModelView)doc.ActiveView;
                view.Scale2=view.Scale2*.72;
                doc.GraphicsRedraw2();
                Application.DoEvents();
            }
            var now=Transforms(doc);
            if(now.Count!=reference[i].Count || now.Any(p=>!reference[i].ContainsKey(p.Key)
                    || !PoseValidation.Matches(reference[i][p.Key],p.Value)))
                throw new Exception("PLAYBACK_POSE_MISMATCH frame=" + i);
            string bmp = Path.Combine(output, "current.bmp");
            if (!doc.SaveBMP(bmp, 1200, 720)) throw new Exception("PLAYBACK_FRAME_EXPORT_FAILED frame=" + i);
            using (var image = new Bitmap(bmp))
                image.Save(Path.Combine(output, i.ToString("D4") + ".gif"), ImageFormat.Gif);
            File.Delete(bmp);
        }
        study.SetTime(0);
        string posesPath=Path.Combine(Root,"playback-poses.json");
        if(recalculated)AtomicJson(posesPath, new {frames=reference});
        return new { study_name=name, duration_s=duration, native_fps=fps, frames=intervals+1, components=parts.Length,
            referenced_parts=expectedParts.Count, indirect_part_parents=dependencies, open_warnings=warnings, recalculated,
            sampled_poses_path=recalculated?posesPath:null };
    }

    static void SelectPlaybackTime(IMotionStudy study,double time,double duration,int frame,string stage) {
        bool accepted=study.SetTime(Argument(time,duration));
        Application.DoEvents();
        double actual=study.GetTime();
        if(Math.Abs(actual-time)>1e-7)throw new Exception("PLAYBACK_CLOCK_MISMATCH " +
            Json.Serialize(new {stage,frame,requested=time,observed=actual,accepted,active=study.IsActive}));
    }
}
