// PID-bound startup, playback and exit helper for dedicated CAD processes.
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System;
using System.IO;
using System.Linq;
using System.Threading;
using System.Diagnostics;
using System.Text;
using SolidWorks.Interop.sldworks;

public partial class Cad {
    public object AcceptanceControl(string action,int expectedPid) {
        global::AcceptanceControl.Stage("before_pid_check",null);
        if(Sw.GetProcessID()!=expectedPid)throw new Exception("OWNED_PID_MISMATCH");
        if(action=="radial_cycle"||action=="scissor_cycle") {
            object cycle=null;string rejection=null;
            try { cycle=action=="radial_cycle"?SolveRadialSlotCycle():ScissorCycle(); }
            catch(InvalidDataException e) { rejection=e.Message; }
            return new {cycle,rejection,exit=AcceptanceControl("exit",expectedPid)};
        }
        if(action=="render_saved_study") {
            object rendered=null;
            string rejection=null;
            try { rendered=RenderSavedStudy(); }
            catch(Exception e) {
                if(e.GetType()!=typeof(Exception) || !e.Message.StartsWith("PLAYBACK_",StringComparison.Ordinal))throw;
                rejection=e.Message;
            }
            if(rendered!=null) {
                string receipt=Path.Combine(Root,"saved-study-rendered.json");
                File.WriteAllText(receipt+".tmp",Json.Serialize(rendered),new UTF8Encoding(false));
                File.Move(receipt+".tmp",receipt);
                global::AcceptanceControl.Stage("saved_study_frames_complete",rendered);
            }
            return new {rendered,rejection,exit=AcceptanceControl("exit",expectedPid)};
        }
        if(action=="show") { Sw.Visible=true;return new{visible_requested=true,pid=expectedPid,documents_written=false}; }
        global::AcceptanceControl.Stage("connected_identity",new{expected_pid=expectedPid,actual_pid=Sw.GetProcessID(),revision=Sw.RevisionNumber(),
            explicit_COM_release_performed=false,scope="diagnostic_observation_not_an_exit_fix"});
        if(action=="exit")global::AcceptanceControl.Stage("native_module_observation",global::AcceptanceControl.Modules(expectedPid));
        global::AcceptanceControl.Stage("before_document_inventory",null);
        var docs=(Sw.GetDocuments() as object[]??new object[0]).Cast<IModelDoc2>().ToArray();
        var inventory=docs.Select(d=>new{path=d.GetPathName(),title=d.GetTitle(),type=d.GetType()}).ToArray();
        global::AcceptanceControl.Stage("document_inventory",new{document_count=docs.Length,documents=inventory});
        if(action=="empty") {
            if(docs.Length!=0)throw new Exception("OWNED_INSTANCE_NOT_EMPTY");
            var timer=Stopwatch.StartNew();
            bool ready=Sw.StartupProcessCompleted,attempted=false;
            global::AcceptanceControl.Stage("startup_observed",new{pid=expectedPid,completed=ready});
            while(!ready&&timer.ElapsedMilliseconds<75000) {
                if(!attempted)attempted=StartupJournal.Acknowledge(expectedPid,()=>
                    Sw.GetProcessID()==expectedPid&&!Sw.CommandInProgress&&Sw.GetDocumentCount()==0&&!Sw.StartupProcessCompleted);
                Thread.Sleep(400);
                ready=Sw.StartupProcessCompleted;
            }
            if(Sw.GetProcessID()!=expectedPid||Sw.GetDocumentCount()!=0)throw new Exception("STARTUP_OWNERSHIP_OR_INVENTORY_CHANGED");
            var result=new{ready,pid=expectedPid,document_count=0,startup_completed=ready,
                journal_notice_ack_attempted=attempted,wait_ms=timer.ElapsedMilliseconds};
            global::AcceptanceControl.Stage("startup_checked",result);
            return result;
        }
        if(action=="exit_empty") {
            if(docs.Length!=0)throw new Exception("OWNED_INSTANCE_NOT_EMPTY_REFUSE_EXIT");
            global::AcceptanceControl.Stage("before_ExitApp",new{pid=expectedPid,document_count=0,empty_only=true});
            Sw.ExitApp();
            global::AcceptanceControl.Stage("after_ExitApp_returned",new{native_exit_code_not_observed_by_helper=true});
            return new{exit_requested=true,pid=expectedPid,empty_only=true,documents_closed=0};
        }
        if(action!="exit")throw new Exception("UNKNOWN_CONTROL_ACTION");
        string prefix=Path.GetFullPath(Root).TrimEnd(Path.DirectorySeparatorChar)+Path.DirectorySeparatorChar;
        if(inventory.Any(d=>String.IsNullOrEmpty(d.path)||!Path.GetFullPath(d.path).StartsWith(prefix,StringComparison.OrdinalIgnoreCase)))
            throw new Exception("NON_OWNED_DOCUMENT_REFUSE_EXIT");
        global::AcceptanceControl.Stage("before_close_documents",new{document_count=docs.Length});
        CloseUserDocuments(inventory.Select(d=>d.path).ToArray());
        global::AcceptanceControl.Stage("after_close_documents",null);
        int remaining=(Sw.GetDocuments() as object[]??new object[0]).Length;
        global::AcceptanceControl.Stage("closed_document_inventory",new{document_count=remaining});
        if(remaining!=0)throw new Exception("DOCUMENTS_STILL_OPEN_REFUSE_EXIT");
        global::AcceptanceControl.Stage("before_ExitApp",new{pid=expectedPid,document_count=remaining});
        Sw.ExitApp();
        global::AcceptanceControl.Stage("after_ExitApp_returned",new{native_exit_code_not_observed_by_helper=true});
        return new{exit_requested=true,pid=expectedPid};
    }
}

// This code runs only during the empty, PID-bound startup of a fresh process.
internal static class StartupJournal {
    internal const string Notice="\u65e0\u6cd5\u751f\u6210\u65e5\u5fd7\u6587\u4ef6\u3002\u81ea\u52a8\u6062\u590d\u5c06\u4e0d\u53ef\u4f7f\u7528\u3002\u53e6\u5916\u4e00\u4e2a SOLIDWORKS \u7a0b\u5e8f\u53ef\u80fd\u5df2\u7ecf\u5728\u6b64\u673a\u5668\u4e0a\u8fd0\u884c\u4e2d\u3002";
    internal const string Ok="\u786e\u5b9a";
    internal sealed class Item {
        public IntPtr Handle;
        public string Class,Text;
        public int Id;
        public bool Active;
    }
    internal static bool Match(Item dialog,Item[] children) {
        return dialog.Active&&dialog.Class=="#32770"&&dialog.Text=="SOLIDWORKS Design"&&
            children.Length==3&&children.All(c=>c.Active)&&
            children.Count(c=>c.Class=="Static"&&c.Text==""&&c.Id==20)==1&&
            children.Count(c=>c.Class=="Static"&&c.Text==Notice&&c.Id==65535)==1&&
            children.Count(c=>c.Class=="Button"&&c.Text==Ok&&c.Id==2)==1;
    }
    delegate bool Visit(IntPtr window,IntPtr unused);
    [DllImport("user32.dll")]static extern bool EnumWindows(Visit visit,IntPtr unused);
    [DllImport("user32.dll")]static extern bool EnumChildWindows(IntPtr parent,Visit visit,IntPtr unused);
    [DllImport("user32.dll")]static extern uint GetWindowThreadProcessId(IntPtr window,out int pid);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)]static extern int GetClassName(IntPtr window,StringBuilder text,int length);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)]static extern int GetWindowText(IntPtr window,StringBuilder text,int length);
    [DllImport("user32.dll")]static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")]static extern bool IsWindowEnabled(IntPtr window);
    [DllImport("user32.dll")]static extern int GetDlgCtrlID(IntPtr window);
    [DllImport("user32.dll")]static extern IntPtr GetParent(IntPtr window);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)]static extern IntPtr SendMessageTimeout(
        IntPtr window,uint message,IntPtr wp,IntPtr lp,uint flags,uint milliseconds,out IntPtr result);
    static bool Owned(IntPtr window,int expected) {
        int pid;
        return GetWindowThreadProcessId(window,out pid)!=0&&pid==expected;
    }
    static Item Read(IntPtr w) {
        var cls=new StringBuilder(128);var text=new StringBuilder(512);
        GetClassName(w,cls,cls.Capacity);GetWindowText(w,text,text.Capacity);
        return new Item{Handle=w,Class=cls.ToString(),Text=text.ToString(),Id=GetDlgCtrlID(w),
            Active=IsWindowVisible(w)&&IsWindowEnabled(w)};
    }
    static IntPtr Find(int pid) {
        var dialogs=new List<Item>();
        if(!EnumWindows((w,u)=>{
            if(Owned(w,pid)&&IsWindowVisible(w)) {
                var item=Read(w);
                if(item.Class=="#32770")dialogs.Add(item);
            }
            return true;
        },IntPtr.Zero)||dialogs.Count!=1)return IntPtr.Zero;
        var dialog=dialogs[0];
        var children=new List<Item>();
        EnumChildWindows(dialog.Handle,(w,u)=>{
            var c=Read(w);
            c.Active=c.Active&&GetParent(w)==dialog.Handle&&Owned(w,pid);
            children.Add(c);
            return true;
        },IntPtr.Zero);
        if(!Match(dialog,children.ToArray()))return IntPtr.Zero;
        return children.Single(c=>c.Class=="Button").Handle;
    }
    internal static bool Acknowledge(int pid,Func<bool> stillEmpty) {
        long created;
        if(!long.TryParse(System.Environment.GetEnvironmentVariable("CLASHMATE_NEW_CAD_FILETIME"),out created)||created<=0)return false;
        var button=Find(pid);
        if(button==IntPtr.Zero)return false;
        using(var process=Process.GetProcessById(pid)){
            if(process.ProcessName!="SLDWORKS"||process.StartTime.ToUniversalTime().ToFileTimeUtc()!=created||
               !stillEmpty()||process.HasExited||Find(pid)!=button||!Owned(button,pid))return false;
            AcceptanceControl.Stage("owned_journal_notice",new{pid,created,document_count=0,auto_recovery_available=false});
            IntPtr ignored;
            // SW 2026 zh-CN reports ID 2 for its sole OK button on this exact dialog.
            bool sent=SendMessageTimeout(button,0x00f5,IntPtr.Zero,IntPtr.Zero,2,2000,out ignored)!=IntPtr.Zero;
            AcceptanceControl.Stage("journal_notice_attempt",new{ack_returned=sent,repeat=false});
            return true;
        }
    }
}

class AcceptanceControl {
    static string eventPath;
    static readonly Stopwatch clock=Stopwatch.StartNew();
    public static void Stage(string stage,object evidence) {
        if(eventPath==null)return;
        string text=Cad.Json.Serialize(new{stage=stage,observed_at_utc=DateTime.UtcNow.ToString("o"),
            elapsed_ms=clock.Elapsed.TotalMilliseconds,helper_pid=Process.GetCurrentProcess().Id,evidence=evidence});
        File.AppendAllText(eventPath,text+System.Environment.NewLine,new UTF8Encoding(false));
    }
    public static object Modules(int pid) {
        try {
            var process=Process.GetProcessById(pid);
            var modules=process.Modules.Cast<ProcessModule>().Select(m=>new{name=m.ModuleName,path=m.FileName}).Take(4096).ToArray();
            return new{status="observed",observed_pid=pid,native_start_utc=process.StartTime.ToUniversalTime().ToString("o"),native_file_version=process.MainModule.FileVersionInfo.FileVersion,
                modules=modules,claim="loaded_binary_modules_not_COM_addin_activation_or_causal_proof"};
        }catch(Exception e){return new{status="unavailable",error=e.Message,hresult=e.HResult};}
    }
    [STAThread] static int Main(string[] a) {
        Console.OutputEncoding=new UTF8Encoding(false);
        try {
            if(a.Length!=4)throw new Exception("CONTROL_ARGUMENTS_REQUIRED");
            eventPath=Path.ChangeExtension(a[3],"stages.jsonl");
            Stage("control_begin",new{action=a[1],expected_sw_pid=Int32.Parse(a[2]),root=Path.GetFullPath(a[0])});
            using(var gate=new Mutex(false,"Local\\SolidWorksClashMate_MechDog_Executor")) {
                Stage("before_mutex_wait",new{maximum_wait_ms=10000});
                if(!gate.WaitOne(10000))throw new Exception("EXECUTOR_MUTEX_BUSY_AFTER_10S");
                try {
                    Stage("before_COM_connect",null);
                    var cad=new Cad(a[0]);
                    Stage("after_COM_connect",null);
                    var result=cad.AcceptanceControl(a[1],Int32.Parse(a[2]));
                    File.WriteAllText(a[3],Cad.Json.Serialize(new{ok=true,result=result}),new UTF8Encoding(false));
                    Stage("result_written",new{helper_return_code=0,native_exit_code_not_proven=true});
                    return 0;
                } finally {gate.ReleaseMutex();}
            }
        }catch(Exception e) {
            try{Stage("control_failed",new{error=e.ToString(),hresult=e.HResult});}catch{}
            if(a.Length==4)File.WriteAllText(a[3],Cad.Json.Serialize(new{ok=false,error=e.ToString()}),new UTF8Encoding(false));
            Console.Error.WriteLine(e.ToString());return 1;
        }
    }
}
