* Original double-stub network, 50 ohms at both ports.
.title Symmetric short stubs with an eighth-wave spacing
.param feed_delay=25p
.options SSTAMP=S
.option out_ts_file=1
.sweepblock frequency_grid 900meg 1100meg 10meg
.sp sweepblock=frequency_grid
.option new_output=1
* Rounded to keep the analytical null close while avoiding a degenerate XSPICE solve.
TstubA input 0 0 0 Z0=50 TD=426.2081912p
Tspacing input 0 junction 0 Z0=50 TD=125p
TstubB junction 0 0 0 Z0=50 TD=426.2081912p
Tfeed junction 0 output 0 Z0=50 TD='feed_delay'
Pinput input 0 port=1 portname="Input" z0='50+j*0'
Poutput output 0 port=2 portname="Output" z0='50+j*0'
.end
