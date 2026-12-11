using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Linq;
using System.Runtime.InteropServices;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

public partial class Cad {
    // One saved top-level configuration is the write target. The other
    // configurations are witnesses, even if their initial states differ.
    const int ConfigurationWriteLimit=8;
    const string ConfigurationGroundRevision="34.0.0";
    const uint FixInThisConfigurationCommand=51605;
    const uint CommandMessage=0x0111, AbortIfWindowHung=0x0002;
    [DllImport("user32.dll",SetLastError=true)]
    static extern uint GetWindowThreadProcessId(IntPtr window,out uint processId);
    [DllImport("user32.dll",EntryPoint="SendMessageTimeoutW",SetLastError=true)]
    static extern IntPtr SendConfigurationCommand(IntPtr window,uint message,UIntPtr command,IntPtr parameter,
        uint flags,uint timeout,out UIntPtr result);
    sealed class ConfigurationWriteScope {
        public string Active;
        public Dictionary<string,SetupState> OtherStates;
        public string[] OtherNames {get{return OtherStates.Keys.ToArray();}}
    }
    ConfigurationWriteScope ReadConfigurationWriteScope(UserModel model,IModelDoc2 doc,HashSet<int> scopedNewMates=null) {
        var active=doc.ConfigurationManager.ActiveConfiguration.Name;
        RequireSetup(active==model.Configuration,"selected_configuration_changed");
        var names=(doc.GetConfigurationNames() as string[]??new string[0]).OrderBy(n=>n,StringComparer.Ordinal).ToArray();
        RequireSetup(names.Length==doc.GetConfigurationCount()&&names.Contains(active)&&names.Distinct(StringComparer.Ordinal).Count()==names.Length&&
            names.Length>1&&names.Length<=ConfigurationWriteLimit,"configuration_inventory_outside_verified_scope");
        var states=new Dictionary<string,SetupState>(StringComparer.Ordinal);
        try {
            foreach(string name in names.Where(n=>n!=active)) {
                ActivateScopedConfiguration(doc,name);
                states.Add(name,ReadSetup(model,doc,scopedNewMates,true));
            }
        } catch(COMException) {
            // A transport failure leaves the native context unknown.
            throw;
        } catch(ComponentInventoryReadFault) {
            throw;
        } catch {
            RestoreScopedConfiguration(doc,active);
            throw;
        }
        RestoreScopedConfiguration(doc,active);
        return new ConfigurationWriteScope{Active=active,OtherStates=states};
    }
    static void ActivateScopedConfiguration(IModelDoc2 doc,string name) {
        var observed=doc.ConfigurationManager.ActiveConfiguration.Name;
        if(observed==name)return;
        if(!doc.ShowConfiguration2(name)||doc.ConfigurationManager.ActiveConfiguration.Name!=name)
            throw new CadFault("COMPONENT_SETUP_UNVERIFIED","未能切换并核验装配配置。",new{reason="configuration_activation_unverified",configuration=name});
    }
    static void RestoreScopedConfiguration(IModelDoc2 doc,string name) {
        try {ActivateScopedConfiguration(doc,name);}
        catch(CadFault error) {throw new NativeCommandStateException(error);}
    }
    static void VerifyOtherConfigurations(ConfigurationWriteScope expected,ConfigurationWriteScope observed,string stage) {
        RequireSetup(expected.Active==observed.Active&&expected.OtherStates.Count==observed.OtherStates.Count&&
            expected.OtherNames.All(observed.OtherStates.ContainsKey),stage+"_configuration_inventory_changed");
        foreach(string name in expected.OtherNames) {
            try {VerifySetup(expected.OtherStates[name],observed.OtherStates[name],new SetupChange[0],stage);}
            catch(CadFault error) {
                throw new CadFault(error.Code,"其他配置的装配状态发生变化。",new{configuration=name,stage,cause=error.Diagnostics});
            }
        }
    }
    static void SuppressNewMateOutsideConfiguration(IFeature mate,ConfigurationWriteScope scope) {
        RequireSetup(mate.SetSuppression2((int)swFeatureSuppressionAction_e.swSuppressFeature,
            (int)swInConfigurationOpts_e.swSpecifyConfiguration,scope.OtherNames),"scoped_mate_suppression_rejected");
    }
    void WriteCurrentConfigurationGround(IModelDoc2 doc) {
        // This command is distinct from IAssemblyDoc.FixComponent and is
        // confined to the measured SolidWorks revision and its own frame.
        RequireSetup(Sw.RevisionNumber()==ConfigurationGroundRevision,"configuration_ground_revision_unverified");
        var active=Sw.ActiveDoc as IModelDoc2;
        RequireSetup(active!=null&&String.Equals(active.GetPathName(),doc.GetPathName(),StringComparison.OrdinalIgnoreCase)&&
            !Sw.CommandInProgress,"configuration_ground_command_requires_active_idle_document");
        var frame=Sw.Frame() as IFrame;
        var window=frame==null?IntPtr.Zero:new IntPtr(frame.GetHWndx64());
        uint processId;UIntPtr reply;
        RequireSetup(window!=IntPtr.Zero&&GetWindowThreadProcessId(window,out processId)!=0&&processId==Sw.GetProcessID(),
            "configuration_ground_frame_identity_unverified");
        if(SendConfigurationCommand(window,CommandMessage,(UIntPtr)FixInThisConfigurationCommand,IntPtr.Zero,
            AbortIfWindowHung,10000,out reply)==IntPtr.Zero)
            throw new NativeCommandStateException(new Win32Exception(Marshal.GetLastWin32Error(),"Current-configuration grounding command did not return"));
    }
}
