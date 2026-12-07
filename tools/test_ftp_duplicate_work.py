import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
import ftp_cloud_batch as batch
import ftp_folder_queue as queue


class DuplicateWorkTests(unittest.TestCase):
    def test_retry_reuses_only_intact_matching_download(self):
        class Remote:
            calls=0
            def download(self,source,local,size):
                self.calls+=1;local.write_bytes(b'good')
        with tempfile.TemporaryDirectory() as folder:
            local=Path(folder)/'a.mp4';remote=Remote();fp={'size':4,'modify':'1'}
            sha=batch.prepared_source(remote,'/a.mp4',local,fp)
            self.assertEqual(batch.prepared_source(remote,'/a.mp4',local,fp),sha)
            self.assertEqual(remote.calls,1)
            local.write_bytes(b'bad!')
            self.assertEqual(batch.prepared_source(remote,'/a.mp4',local,fp),sha)
            self.assertEqual(remote.calls,2)
            batch.prepared_source(remote,'/a.mp4',local,{**fp,'modify':'2'})
            self.assertEqual(remote.calls,3)
    def test_parent_root_covers_nested_root_only_when_recursive(self):
        config={'source_folders':['/music/a','/music','/music2'],'recursive':True}
        with patch.object(queue,'run',return_value=0) as run:
            queue.run_folders(config,object())
        self.assertEqual([c.args[0]['input_folder'] for c in run.call_args_list],['/music','/music2'])
        with patch.object(queue,'run',return_value=0) as run:
            queue.run_folders({**config,'recursive':False},object())
        self.assertEqual(run.call_count,3)

    def test_normalized_exact_copy_preferred_but_live_mix_retained(self):
        class Tree:
            def list(self,folder):
                return {
                    '/music':[('song.mp4',{'type':'file','size':'12'}),
                              ('song live.mp4',{'type':'file','size':'13'}),
                              ('normalization-mp4',{'type':'dir'})],
                    '/music/normalization-mp4':[('MP4',{'type':'dir'})],
                    '/music/normalization-mp4/MP4':[('song.mp4',{'type':'file','size':'10'})],
                }[folder]
        groups=list(batch.discover_groups(Tree(),'/music','/music/karaoke',True,['.mp4'],True))
        paths=[p for _,items in groups for p,_ in items]
        self.assertEqual(paths,['/music/song live.mp4','/music/normalization-mp4/MP4/song.mp4'])
        all_paths=[p for _,items in batch.discover_groups(Tree(),'/music','/music/karaoke',True,['.mp4']) for p,_ in items]
        self.assertEqual(len(all_paths),3)

    def test_normalized_folder_inside_mp4_prefers_matching_file(self):
        class Tree:
            def list(self,folder):
                return {
                    '/music/MP4': [('song.mp4',{'type':'file','size':'12'}),
                                   ('live.mp4',{'type':'file','size':'13'}),
                                   ('normalized',{'type':'dir'})],
                    '/music/MP4/normalized': [('song.mp4',{'type':'file','size':'10'})],
                }[folder]
        paths=[p for _,items in batch.discover_groups(Tree(),'/music/MP4','/music/MP4/karaoke',True,['.mp4'],True) for p,_ in items]
        self.assertEqual(paths,['/music/MP4/live.mp4','/music/MP4/normalized/song.mp4'])

    def test_empty_normalized_file_does_not_hide_original(self):
        class Tree:
            def list(self,folder):
                if folder=='/music':return [('a.mp4',{'type':'file','size':'10'}),('normalization-mp4',{'type':'dir'})]
                return [('a.mp4',{'type':'file','size':'0'})]
        groups=list(batch.discover_groups(Tree(),'/music','/music/karaoke',True,['.mp4'],True))
        self.assertIn('/music/a.mp4',[p for _,items in groups for p,_ in items])

    def test_sibling_mp4_folder_and_normalization_tree(self):
        class Tree:
            def list(self,folder):
                return {'/music':[('MP4',{'type':'dir'}),('normalization-mp4',{'type':'dir'})],
                        '/music/MP4':[('song.mp4',{'type':'file','size':'10'}),('different mix.mp4',{'type':'file','size':'11'})],
                        '/music/normalization-mp4':[('MP4',{'type':'dir'})],
                        '/music/normalization-mp4/MP4':[('song.mp4',{'type':'file','size':'12'})]}[folder]
        paths=[p for _,items in batch.discover_groups(Tree(),'/music','/music/karaoke',True,['.mp4'],True) for p,_ in items]
        self.assertEqual(paths,['/music/MP4/different mix.mp4','/music/normalization-mp4/MP4/song.mp4'])

if __name__=='__main__':unittest.main()
