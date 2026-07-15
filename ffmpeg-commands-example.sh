ffmpeg -ss 00:06:08 -i cam_output_015.mp4 -t 00:00:11 -c copy validations/bus_rl.mp4
ffmpeg -ss 00:13:12 -i cam_output_015.mp4 -t 00:00:20 -c copy validations/truck_to_our.mp4
ffmpeg -ss 00:19:20 -i cam_output_015.mp4 -t 00:00:20 -c copy validations/truck2_lr.mp4
ffmpeg -ss 00:21:30 -i cam_output_015.mp4 -t 00:00:08 -c copy validations/transports1_lr.mp4
ffmpeg -ss 00:26:45 -i cam_output_015.mp4 -t 00:00:15 -c copy validations/truck5_rl.mp4
ffmpeg -ss 00:06:08 -i cam_output_015.mp4 -t 00:00:11 -c copy validations/.mp4


ffmpeg -ss 00:24:00 -i video_20260701/cam_5019_20260701_073603__20260701_084804.mp4 -t 00:00:50 -c copy validations/073603__20260701_084804.mp4
ffmpeg -ss 00:12:40 -i video_20260701/cam_5019_20260701_073603__20260701_084804.mp4 -t 00:05:50 -c copy validations/073603__20260701_084804_3.mp4
ffmpeg -ss 01:07:49 -i video_20260701/cam_5019_20260701_144809__20260701_160010.mp4 -t 00:00:15 -c copy validations/144809__20260701_160010.mp4
ffmpeg -ss 00:42:40 -i video_20260701/cam_5019_20260701_122407__20260701_133608.mp4 -t 00:00:22 -c copy video_test/122407__20260701_133608.mp4



# 1 truck + 2 cars
ffmpeg -ss 00:53:02 -i cam_5019_20260701_040000__20260701_160000.mp4 -t 00:00:10 -c copy video_test/short_from_long_2.mp4
# 1 truck + 1 car/bus
ffmpeg -ss 10:53:45 -i cam_5019_20260701_040000__20260701_160000.mp4 -t 00:00:13 -c copy video_test/short_from_long_4.mp4
# 1 truck + 1 car
ffmpeg -ss 10:58:55 -i cam_5019_20260701_040000__20260701_160000.mp4 -t 00:00:17 -c copy video_test/short_from_long_5.mp4
# TO our elevator - 1 truck (DO NOT count)
video_test/144809__20260701_160010.mp4
# TO our elevator - 1 truck (DO NOT count)
video_test/122407__20260701_133608.mp4


for i in $(ls validations); do echo "====> Running vehicle-monitor on $i"; uv run vehicle-monitor --source /home/dima/python-proj/Nibulon/vehicle_monitor_app_2/validations/$i --evidence-dir /home/dima/python-proj/Nibulon/vehicle_monitor_app_2/validations_evidance --save-video /home/dima/python-proj/Nibulon/vehicle_monitor_app_2/validations_annotated/$i; done

uv run vehicle-monitor --source /home/dima/python-proj/Nibulon/vehicle_monitor_app/vehicle_monitor_app/video_elevator_road/cam_output_015.mp4 --evidence-dir data/015/evidance --save-video data/015/annotated.mp4


uv run vehicle-monitor --source 2h.mp4 --evidence-dir data/2h/evidance --save-video data/2h/annotated.mp4


for f in $(ls); do
  echo "file '$PWD/$f'"
done > files.txt

ffmpeg -f concat -safe 0 -i files_4v.txt -c copy 2h.mp4 



scp -i /home/dima/CREDENTIALS/mykolenko.pem /home/dima/python-proj/Nibulon/vehicle_monitor_app_2/axxon_archive_download_hooks.py mykolenko@192.168.210.36:~/download-video/


---------------------------------
---------------------------------
---------------------------------
---------------------------------


http://192.168.209.133:8085/web2/secure/video/action.do?version=4.10.0.0&video_in=CAM:5019&command=arc.play&time_from=2026-06-22T13:04:52.312+04:00&time_to=2026-06-22T13:16:31.873+04:00&login=foto&password=vfotov&speed_factor=1


FAST_URL="http://192.168.209.133:8085/web2/secure/video/action.do?version=4.10.0.0&video_in=CAM:5019&command=arc.play&time_from=2026-06-22T13:04:52.312+04:00&time_to=2026-06-22T13:16:31.873+04:00&login=foto&password=vfotov&speed_factor=0&fps=12&imageWidth=704&imageHeight=576"


ffmpeg \
  -i cam_output_026_script.mp4 \
  -an \
  -vf "scale=704:576:flags=lanczos" \
  -c:v libx265 \
  -preset fast \
  -b:v 422k \
  -pix_fmt yuv420p \
  -tag:v hev1 \
  cam_output_026_704x576.mp4










 ✘ dima@dima-Ubuntu22  ~  BASE='http://192.168.209.133'

RESPONSE=$(curl -fsS \
  -u 'foto:vfotov' \
  -H 'Content-Type: application/json' \
  -X POST \
  -d '{
    "CameraId": "5019",
    "From": "2026-06-22T09:04:52Z",
    "To": "2026-06-22T09:16:31Z",
    "Format": "mp4"
  }' \
  "$BASE/createarchivetask")

echo "$RESPONSE"
{
    "CameraId" : "5019",
    "From" : "2026-06-22T09:04:52Z",
    "To" : "2026-06-22T09:16:31Z",
    "ArchiveTaskId" : "d4d8ca19-d14c-4b48-ad37-120ec4fcb205",
    "ErrorMessage" : null,
    "State" : "Created"
}
 

 ✘ dima@dima-Ubuntu22  ~  TASK_ID='d4d8ca19-d14c-4b48-ad37-120ec4fcb205'

 ✘ dima@dima-Ubuntu22  ~  curl -fsS \
  -u 'foto:vfotov' \
  "http://192.168.209.133/getarchivetaskstatus?archivetaskid=$TASK_ID"
{
    "Percents" : "100",
    "Url" : "http://192.168.209.133/downloadavifile?file=d4d8ca19-d14c-4b48-ad37-120ec4fcb205",
    "CameraId" : "5019",
    "From" : "2026-06-22T09:04:52.000+03:00",
    "To" : "2026-06-22T09:16:31.000+03:00",
    "ArchiveTaskId" : "d4d8ca19-d14c-4b48-ad37-120ec4fcb205",
    "ErrorMessage" : null,
    "State" : "ReadyForDownload"
}


 dima@dima-Ubuntu22  ~  ./video_download_arch.sh  
State=ReadyForDownload, progress=100%
Downloading: http://192.168.209.133/downloadavifile?file=d4d8ca19-d14c-4b48-ad37-120ec4fcb205
  % Total    % Received % Xferd  Average Speed  Time    Time    Time   Current
                                 Dload  Upload  Total   Spent   Left   Speed
100 71.73M 100 71.73M   0      0  1.83M      0   00:39   00:39          1.87M
Saved: cam_output_026_script.mp4
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'cam_output_026_script.mp4':
  Metadata:
    major_brand     : isom
    minor_version   : 512
    compatible_brands: isomiso2mp41
    encoder         : Lavf58.29.100
    comment         : <?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
                    : <!DOCTYPE boost_serialization>
                    : <boost_serialization signature="serialization::archive" version="9">
                    : <recinfo class_id="0" tracking_level="0" version="1">
                    : 	<time_zone>120</time_zone>
                    : 	<camera class_id="1" tracking_level="0" version="0">
                    : 		<count>1</count>
                    : 		<item_version>1</item_version>
                    : 		<item class_id="2" tracking_level="0" version="1">
                    : 			<id>5019</id>
                    : 			<name>Camera 5019</name>
                    : 			<video class_id="3" tracking_level="0" version="0">
                    : 				<count>1</count>
                    : 				<item_version>0</item_version>
                    : 				<item>Axxon PSIM Video 5019</item>
                    : 			</video>
                    : 			<audio>
                    : 				<count>0</count>
                    : 				<item_version>0</item_version>
                    : 			</audio>
                    : 			<text>
                    : 				<count>0</count>
                    : 				<item_version>0</item_version>
                    : 			</text>
                    : 			<titles class_id="4" tracking_level="0" version="0">
                    : 				<count>0</count>
                    : 				<item_version>0</item_version>
                    : 			</titles>
                    : 			<records class_id="5" tracking_level="0" version="0">
                    : 				<count>1</count>
                    : 				<item_version>0</item_version>
                    : 				<item class_id="6" tracking_level="0" version="0">
                    : 					<streams>
                    : 						<count>1</count>
                    : 						<item_version>0</item_version>
                    : 						<item>Axxon PSIM Video 5019</item>
                    : 					</streams>
                    : 					<start>2026-06-22T09:04:50.088</start>
                    : 					<end>2026-06-22T09:16:31.099</end>
                    : 				</item>
                    : 			</records>
                    : 			<settings class_id="7" tracking_level="0" version="1">
                    : 				<lens>None</lens>
                    : 				<position>0</position>
                    : 				<display>0</display>
                    : 				<x>0</x>
                    : 				<y>0</y>
                    : 				<w>0</w>
                    : 				<h>0</h>
                    : 			</settings>
                    : 		</item>
                    : 	</camera>
                    : </recinfo>
                    : </boost_serialization>
                    : 
                    : 
  Duration: 00:11:41.01, start: 0.000000, bitrate: 858 kb/s
  Stream #0:0[0x1](und): Video: hevc (Main) (hev1 / 0x31766568), yuv420p(tv), 1920x1080, 846 kb/s, 8 fps, 8 tbr, 16k tbn (default)
    Metadata:
      handler_name    : VideoHandler
      vendor_id       : [0][0][0][0]



---